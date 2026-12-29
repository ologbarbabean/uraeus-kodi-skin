"""TMDb v3 client with caching.

Works with either a v3 API key or a v4 read-access token (starts with "eyJ").
Commercial use of TMDb data needs a TMDb commercial license.
"""
import os
from concurrent.futures import ThreadPoolExecutor

from . import cache
from .common import HTTPError, http, log, setting, setting_bool, setting_int

# URAEUS_TMDB_BASE / URAEUS_IMG_BASE let the dev mock server stand in (tools/mock_tmdb.py)
BASE = os.environ.get("URAEUS_TMDB_BASE", "https://api.themoviedb.org/3")
IMG = os.environ.get("URAEUS_IMG_BASE", "https://image.tmdb.org/t/p/")
DAY = 86400


def _key():
    k = setting("tmdb_key").strip()
    if not k:
        try:
            from .credentials import TMDB_DEFAULT_KEY  # noqa: optional, git-ignored
            k = TMDB_DEFAULT_KEY
        except ImportError:
            k = ""
    return k


def configured():
    return bool(_key())


def lang():
    return setting("language", "en-US")


def region():
    return setting("region", "US").upper()


def get(path, ttl=None, **params):
    """GET a TMDb endpoint (cached)."""
    key = _key()
    if not key:
        raise HTTPError(401, "No TMDb key configured")
    params.setdefault("language", lang())
    if ttl is None:
        ttl = setting_int("cache_hours", 6) * 3600
    ck = "tmdb:" + path + "?" + "&".join(f"{k}={params[k]}" for k in sorted(params))
    hit = cache.get(ck)
    if hit is not None:
        return hit
    headers = {}
    if key.startswith("eyJ"):
        headers["Authorization"] = "Bearer " + key
    else:
        params["api_key"] = key
    _, data = http("GET", BASE + path, params=params, headers=headers)
    cache.put(ck, data, ttl)
    return data


def img(path, size="w500"):
    return IMG + size + path if path else ""


# TMDb image sizes per artwork kind, for a 1080p and a 4K interface.
# Sized to what the skin draws (e.g. a 232px poster card) so 1080p boxes don't
# waste memory, and 4K layouts get sharp art instead of upscaled 1080p art.
ART_SIZES = {
    "hd":  {"poster": "w342", "poster_big": "w500", "fanart": "w1280", "landscape": "w780",
            "still": "original", "logo": "w500", "profile": "w185"},
    "uhd": {"poster": "w780", "poster_big": "w780", "fanart": "original", "landscape": "w1280",
            "still": "original", "logo": "original", "profile": "h632"},
}


def art_profile():
    """'uhd' when the 4K layout is active (or forced in settings), else 'hd'."""
    from .common import home_get, setting_int
    choice = setting_int("art_quality", 0)          # 0 auto, 1 standard, 2 4K
    if choice == 1:
        return "hd"
    if choice == 2:
        return "uhd"
    return "uhd" if home_get("guires") == "2160" else "hd"


def art(path, kind):
    return img(path, ART_SIZES[art_profile()][kind])


# ---------------------------------------------------------------- lists

def trending(media="all", window="week", page=1):
    return get(f"/trending/{media}/{window}", page=page)["results"]


def list_(media, kind, page=1):
    """media: movie|tv ; kind: popular|top_rated|now_playing|upcoming|on_the_air|airing_today"""
    extra = {"region": region()} if kind in ("now_playing", "upcoming") else {}
    res = get(f"/{media}/{kind}", page=page, **extra)["results"]
    for r in res:
        r.setdefault("media_type", media)
    return res


def discover(media, page=1, **filters):
    p = {"sort_by": "popularity.desc", "include_adult": str(setting_bool("include_adult")).lower(), "page": page}
    if "with_watch_providers" in filters:
        p["watch_region"] = region()
        p["with_watch_monetization_types"] = "flatrate|free|ads"
    p.update(filters)
    res = get(f"/discover/{media}", **p)["results"]
    for r in res:
        r["media_type"] = media
    return res


def search(media, query, page=1):
    res = get(f"/search/{media}", ttl=3600, query=query, page=page,
              include_adult=str(setting_bool("include_adult")).lower())["results"]
    for r in res:
        r["media_type"] = media
    return res


def person_credits(person_id, media):
    """Titles a person appeared in, most popular first."""
    data = get(f"/person/{person_id}/{media}_credits", ttl=DAY)
    seen, out = set(), []
    for r in sorted(data.get("cast", []) + data.get("crew", []), key=lambda r: -(r.get("popularity") or 0)):
        if r["id"] not in seen:
            seen.add(r["id"])
            r["media_type"] = media
            out.append(r)
    return out


def genres(media):
    data = get(f"/genre/{media}/list", ttl=30 * DAY)
    return {g["id"]: g["name"] for g in data.get("genres", [])}


def providers_catalog(media):
    """All watch providers for the region: name -> id."""
    data = get(f"/watch/providers/{media}", ttl=7 * DAY, watch_region=region())
    return {p["provider_name"]: p["provider_id"] for p in data.get("results", [])}


# ---------------------------------------------------------------- details

def details(media, tmdb_id):
    append = "credits,videos,images,watch/providers,recommendations,external_ids," + \
             ("release_dates" if media == "movie" else "content_ratings")
    return get(f"/{media}/{tmdb_id}", ttl=DAY, append_to_response=append,
               include_image_language=lang().split("-")[0] + ",null",
               include_video_language=lang().split("-")[0] + ",null")


def details_lite(media, tmdb_id):
    """Cheaper lookup used to decorate Trakt items with art/plot."""
    return get(f"/{media}/{tmdb_id}", ttl=7 * DAY)


def find_many(pairs, workers=8):
    """[(media, id)] -> list of detail dicts (None for failures), fetched in parallel."""
    def one(p):
        try:
            return details_lite(*p)
        except HTTPError as e:
            log(f"TMDb lookup {p} failed: {e}")
            return None
    with ThreadPoolExecutor(max_workers=workers) as ex:
        return list(ex.map(one, pairs))


def season(tv_id, number):
    return get(f"/tv/{tv_id}/season/{number}", ttl=DAY)


def where_to_watch(det):
    """Provider names (flatrate/free/ads) for our region from a details() payload."""
    r = (det.get("watch/providers") or {}).get("results", {}).get(region(), {})
    names = []
    for kind in ("flatrate", "free", "ads"):
        for p in r.get(kind, []):
            if p["provider_name"] not in names:
                names.append(p["provider_name"])
    return names


def certification(media, det):
    reg = region()
    if media == "movie":
        for r in (det.get("release_dates") or {}).get("results", []):
            if r.get("iso_3166_1") == reg:
                for d in r.get("release_dates", []):
                    if d.get("certification"):
                        return d["certification"]
    else:
        for r in (det.get("content_ratings") or {}).get("results", []):
            if r.get("iso_3166_1") == reg and r.get("rating"):
                return r["rating"]
    return ""


def best_logo(det):
    logos = (det.get("images") or {}).get("logos") or []
    want = lang().split("-")[0]
    # Kodi can't draw SVG. TMDb's "original" size serves the SVG itself (sized ones are PNG), and
    # 4K art quality asks for "original": prefer PNG logos (Stranger Things' first logo is an SVG).
    logos = sorted(logos, key=lambda l: l["file_path"].lower().endswith(".svg"))
    for l in logos:
        if l.get("iso_639_1") == want:
            return _logo_url(l["file_path"])
    return _logo_url(logos[0]["file_path"]) if logos else ""


def _logo_url(path):
    u = art(path, "logo")
    if path.lower().endswith(".svg") and "/original/" in u:
        u = u.replace("/original/", "/w500/")  # sized versions are rasterised to PNG
    return u


def trailer_keys(det):
    """Every YouTube video for the title, best first: trailers before teasers and clips,
    official before fan uploads."""
    vids = (det.get("videos") or {}).get("results") or []
    vids = sorted(vids, key=lambda v: (v.get("type") != "Trailer", not v.get("official")))
    return [v["key"] for v in vids if v.get("site") == "YouTube" and v.get("key")]


def all_trailer_keys(media, tmdb_id):
    """Every YouTube video for the title in any language: the details call only asks for the
    viewer's language, and some titles (Running Man) only have one video there."""
    return trailer_keys({"videos": get(f"/{media}/{tmdb_id}/videos", ttl=DAY)})


def trailer_key(det):
    keys = trailer_keys(det)
    return keys[0] if keys else None
