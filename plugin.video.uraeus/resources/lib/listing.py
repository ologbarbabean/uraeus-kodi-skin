"""Turn TMDb/Trakt data into Kodi ListItems for the skin's rows and info page."""
import time
import xbmc
import xbmcgui

from . import services, tmdb, trakt
from .common import HTTPError, log, url

MEDIA_KODI = {"movie": "movie", "tv": "tvshow"}


_INVISIBLE = dict.fromkeys(map(ord, "\ufeff\u200b\u200c\u200d\u2060\u00ad"), None)


def clean_text(t):
    """TMDb text sometimes starts with a BOM or zero-width space, which Kodi's fonts draw as a box."""
    return (t or "").translate(_INVISIBLE).strip()


def _year(d):
    return int(d[:4]) if d and d[:4].isdigit() else 0


def _genre_names(item, media):
    if item.get("genres"):
        return [g["name"] for g in item["genres"]]
    try:
        names = tmdb.genres(media)
    except HTTPError:
        return []
    return [names.get(g, names.get(str(g), "")) for g in item.get("genre_ids", []) if names.get(g) or names.get(str(g))]


def title_item(it, media=None, extra_props=None):
    """A movie or show card. Clicking it opens the Uraeus info page."""
    media = media or it.get("media_type")
    if media not in ("movie", "tv"):
        return None
    title = it.get("title") or it.get("name") or ""
    li = xbmcgui.ListItem(label=title, offscreen=True)
    tag = li.getVideoInfoTag()
    tag.setMediaType(MEDIA_KODI[media])
    tag.setTitle(title)
    tag.setOriginalTitle(it.get("original_title") or it.get("original_name") or title)
    tag.setPlot(clean_text(it.get("overview")))
    date = it.get("release_date") or it.get("first_air_date") or ""
    if _year(date):
        tag.setYear(_year(date))
        tag.setPremiered(date)
    tag.setGenres(_genre_names(it, media))
    if it.get("vote_average"):
        tag.setRating(round(float(it["vote_average"]), 1), int(it.get("vote_count") or 0), "tmdb", True)
    if it.get("runtime"):
        tag.setDuration(int(it["runtime"]) * 60)
    tag.setUniqueIDs({"tmdb": str(it["id"])}, "tmdb")
    li.setArt({
        "poster": tmdb.art(it.get("poster_path"), "poster"),
        "fanart": tmdb.art(it.get("backdrop_path"), "fanart"),
        "landscape": tmdb.art(it.get("backdrop_path"), "landscape"),
        "thumb": tmdb.art(it.get("poster_path"), "poster"),
    })
    li.setProperty("tmdb_id", str(it["id"]))
    li.setProperty("tmdb_type", media)
    li.setProperty("IsPlayable", "false")
    for k, v in (extra_props or {}).items():
        li.setProperty(k, v)
    return url(action="open", type=media, id=it["id"]), li, False


def add_titles(results, media=None, extra_props=None, limit=40):
    out, seen = [], set()
    for it in results:
        m = media or it.get("media_type")
        key = (m, it.get("id"))
        if key in seen:
            continue
        seen.add(key)
        entry = title_item(it, m, extra_props)
        if entry:
            out.append(entry)
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------- row sources

def interleave(a, b):
    out = []
    for x, y in zip(a, b):
        out += [x, y]
    longer = a if len(a) > len(b) else b
    return out + longer[len(out) // 2:]


def src_trending(p):
    return add_titles(tmdb.trending(p.get("media", "all")))


def src_list(p):
    return add_titles(tmdb.list_(p["media"], p["kind"]), p["media"])


def src_genre(p):
    return add_titles(tmdb.discover(p["media"], with_genres=p["genre"]), p["media"])


def src_service(p):
    svc = services.by_key(p["svc"])
    if not svc:
        return []
    medias = ["movie", "tv"] if p.get("media", "mixed") == "mixed" else [p["media"]]
    lists = []
    for m in medias:
        ids = services.provider_ids(svc, tmdb.providers_catalog(m))
        if not ids:
            continue
        lists.append(add_titles(tmdb.discover(m, with_watch_providers="|".join(ids)), m,
                                {"providers": svc["name"]}))
    if not lists:
        return []
    return interleave(*lists) if len(lists) == 2 else lists[0]


def _trakt_titles(rows, media_hint=None):
    """Trakt rows -> TMDb-decorated title items (parallel lookups, cached)."""
    pairs = []
    for r in rows or []:
        node, media = (r.get("movie"), "movie") if r.get("movie") else (r.get("show"), "tv")
        if not node:
            node, media = r, media_hint
        tid = (node.get("ids") or {}).get("tmdb")
        if tid and media:
            pairs.append((media, tid))
    dets = tmdb.find_many(pairs)
    out = []
    for (media, _), d in zip(pairs, dets):
        if d:
            e = title_item(d, media)
            if e:
                out.append(e)
    return out


def src_trakt_watchlist(p):
    m = p.get("media", "mixed")
    if m == "movie":
        return _trakt_titles(trakt.watchlist("movies"))
    if m == "tv":
        return _trakt_titles(trakt.watchlist("shows"))
    return interleave(_trakt_titles(trakt.watchlist("movies")), _trakt_titles(trakt.watchlist("shows")))


def src_trakt_recs(p):
    m = p.get("media", "movie")
    return _trakt_titles(trakt.recommendations("movies" if m == "movie" else "shows"), m)


def src_trakt_playback(p):
    out = []
    rows = (trakt.playback("movies") or []) + (trakt.playback("episodes") or [])
    rows.sort(key=lambda r: r.get("paused_at", ""), reverse=True)
    pairs, meta = [], []
    for r in rows:
        if len(pairs) >= 20:
            break
        # newest first, so the first row for a title is the one to resume; skip older ones
        if r.get("movie"):
            tid = r["movie"]["ids"].get("tmdb")
            if tid and ("movie", tid) not in pairs:
                pairs.append(("movie", tid))
                meta.append((r, None))
        elif r.get("show"):
            tid = r["show"]["ids"].get("tmdb")
            if tid and ("tv", tid) not in pairs:
                pairs.append(("tv", tid))
                meta.append((r, r.get("episode")))
    for (media, _), d, (r, ep) in zip(pairs, tmdb.find_many(pairs), meta):
        if not d:
            continue
        e = title_item(d, media)
        if not e:
            continue
        _, li, _ = e
        tag = li.getVideoInfoTag()
        runtime = (d.get("runtime") or (d.get("episode_run_time") or [45])[0] or 45) * 60
        tag.setResumePoint(runtime * float(r.get("progress", 0)) / 100.0, runtime)
        if ep:
            show = d.get("name") or r["show"].get("title") or ""
            li.setLabel(f"S{ep['season']:02d}E{ep['number']:02d} · {show}".strip(" ·"))
        out.append(e)
    return out


def _jellyfin_titles():
    """{(media, tmdb id)} of everything on the customer's server."""
    from . import jellyfin
    return ({("movie", k) for k in jellyfin._tmdb_map("Movie")}
            | {("tv", k) for k in jellyfin._tmdb_map("Series")})


def src_continue(p):
    """Continue watching: your own library (Jellyfin) first, then Trakt's playback progress.

    Jellyfin decides for every title on the server. Trakt keeps an old half-watched entry for a
    show long after Jellyfin has moved on, so the two together showed the wrong episode."""
    from . import jellyfin
    jf, owned = [], set()
    if jellyfin.connected():
        try:
            jf = src_jf_continue(p)
            for _, li, _ in jf:
                li.setProperty("badge", "Your library")
            owned = _jellyfin_titles()
        except HTTPError as e:
            log(f"jellyfin continue failed: {e}")
    tr = []
    if trakt.authed():
        try:
            tr = [e for e in src_trakt_playback(p)
                  if (e[1].getProperty("tmdb_type"), e[1].getProperty("tmdb_id")) not in owned]
        except HTTPError as e:  # Trakt being away must not hide the customer's own library
            log(f"trakt continue failed: {e}")
    return jf + tr


def src_trakt_calendar(p):
    out = []
    rows = trakt.calendar_shows() or []
    pairs = [("tv", r["show"]["ids"]["tmdb"]) for r in rows if r.get("show", {}).get("ids", {}).get("tmdb")]
    eps = [r for r in rows if r.get("show", {}).get("ids", {}).get("tmdb")]
    for r, d in zip(eps, tmdb.find_many(pairs)):
        if not d:
            continue
        e = title_item(d, "tv")
        if e:
            ep = r.get("episode", {})
            e[1].setLabel(f"S{ep.get('season', 0):02d}E{ep.get('number', 0):02d} · {d.get('name') or r['show'].get('title') or ''}")
            out.append(e)
    return out


def src_signin(p):
    li = xbmcgui.ListItem(label="Sign in to Trakt", offscreen=True)
    card = "special://home/addons/plugin.video.uraeus/resources/media/card_signin.png"
    li.setArt({"thumb": card, "landscape": card, "fanart": ""})
    if trakt.has_app():
        li.getVideoInfoTag().setPlot("Sync what you watch, keep a list, and get recommendations.")
    else:
        li.getVideoInfoTag().setPlot("Trakt sign-in isn't set up on this box yet. Your installer adds it.")
    li.setProperty("IsPlayable", "false")
    return [(url(action="trakt_auth"), li, False)]


# ---------------------------------------------------------------- Library tab: the customer's Jellyfin, closed
# Everything here comes from their own server (art, text, play). No TMDb lookups and no
# streaming-service pages: a click plays from the server or picks an episode.

def _jf_art(it):
    from . import jellyfin
    tags = it.get("ImageTags") or {}
    iid = it["Id"]
    poster = jellyfin.image_url(iid, "Primary", 500) if tags.get("Primary") else ""
    if it.get("BackdropImageTags"):
        fanart = jellyfin.image_url(iid, "Backdrop", 1920)
    elif it.get("ParentBackdropItemId"):
        fanart = jellyfin.image_url(it["ParentBackdropItemId"], "Backdrop", 1920)
    else:
        fanart = ""
    if it.get("Type") == "Episode":
        # the episode's own still, else the show's backdrop
        landscape = jellyfin.image_url(iid, "Primary", 780) if tags.get("Primary") else fanart
        series_poster = (jellyfin.image_url(it["SeriesId"], "Primary", 500)
                         if it.get("SeriesId") and it.get("SeriesPrimaryImageTag") else "")
        return {"poster": series_poster or poster, "thumb": landscape, "landscape": landscape, "fanart": fanart}
    landscape = jellyfin.image_url(iid, "Thumb", 780) if tags.get("Thumb") else (fanart or poster)
    return {"poster": poster, "thumb": poster, "landscape": landscape, "fanart": fanart}


def jf_item(it, resume=False):
    """A Jellyfin movie, show or episode as a card. Movies/episodes play; a show opens its episodes."""
    from . import jellyfin
    kind = it.get("Type")
    title = it.get("Name", "")
    li = xbmcgui.ListItem(label=title, offscreen=True)
    tag = li.getVideoInfoTag()
    tag.setTitle(title)
    tag.setPlot(clean_text(it.get("Overview")))
    if it.get("ProductionYear"):
        tag.setYear(int(it["ProductionYear"]))
    if it.get("Genres"):
        tag.setGenres(it["Genres"])
    if it.get("OfficialRating"):
        tag.setMpaa(it["OfficialRating"])
    if it.get("CommunityRating"):
        tag.setRating(round(float(it["CommunityRating"]), 1), 0, "jellyfin", True)
    ud = it.get("UserData") or {}
    total = (it.get("RunTimeTicks") or 0) / jellyfin.TICKS
    if total:
        tag.setDuration(int(total))
        if ud.get("PlaybackPositionTicks"):
            tag.setResumePoint(ud["PlaybackPositionTicks"] / jellyfin.TICKS, total)
    if ud.get("Played"):
        tag.setPlaycount(1)
    if kind == "Episode":
        tag.setMediaType("episode")
        show = it.get("SeriesName", "")
        tag.setTvShowTitle(show)
        s, e = int(it.get("ParentIndexNumber") or 0), int(it.get("IndexNumber") or 0)
        tag.setSeason(s)
        tag.setEpisode(e)
        li.setLabel(f"S{s:02d}E{e:02d} · {show}".strip(" ·") if s else f"{title} · {show}".strip(" ·"))
        tag.setPlot(clean_text(f"{title}. {it.get('Overview') or ''}".strip(". ")))
    else:
        tag.setMediaType("tvshow" if kind == "Series" else "movie")
    li.setArt(_jf_art(it))
    li.setProperty("IsPlayable", "false")
    li.setProperty("jellyfin_id", it["Id"])
    if kind == "Series":
        return url(action="jellyfin_show", item=it["Id"]), li, False
    return url(action="jellyfin_play", item=it["Id"], resume="1" if resume else None), li, False


def _jf_safe(fn, *a):
    from . import jellyfin
    if not jellyfin.connected():
        return []
    try:
        return fn(*a)
    except HTTPError as e:
        log(f"jellyfin row failed: {e}")
        raise


def src_jf_continue(p):
    """In-progress movies and episodes, then the next episode of shows already started."""
    from . import jellyfin
    shows, resume = set(), []
    for r in _jf_safe(jellyfin.resume_items):  # newest first: one tile per show, the latest episode
        if r.get("SeriesId") in shows:
            continue
        if r.get("SeriesId"):
            shows.add(r["SeriesId"])
        resume.append(r)
    # next up: skip extras (season 0), which Jellyfin can offer before the real episodes
    nxt = [n for n in _jf_safe(jellyfin.next_up)
           if n.get("SeriesId") not in shows and int(n.get("ParentIndexNumber") or 0) > 0]
    return [jf_item(it, resume=True) for it in resume + nxt]


def src_jf_first(p):
    """The Library tab's first row. With the server off the whole tab would be blank, so this row
    says why and offers to try again; the rows under it stay away."""
    try:
        return src_jf_continue(p)
    except HTTPError as e:
        if e.status:
            raise
    li = xbmcgui.ListItem(label="Can't reach your server · Try again", offscreen=True)
    card = "special://home/addons/plugin.video.uraeus/resources/media/card_jellyfin_away.png"
    li.setArt({"thumb": card, "landscape": card, "fanart": ""})
    li.setProperty("IsPlayable", "false")
    return [(url(action="jellyfin_retry"), li, False)]


def _jf_library(kind):
    from . import jellyfin
    try:
        return [jf_item(it) for it in _jf_safe(jellyfin.library, kind)]
    except HTTPError as e:
        if e.status:
            raise
        return []


def src_jf_movies(p):
    return _jf_library("Movie")


def src_jf_shows(p):
    return _jf_library("Series")


def src_jf_connect(p):
    li = xbmcgui.ListItem(label="Connect your Jellyfin server", offscreen=True)
    card = "special://home/addons/plugin.video.uraeus/resources/media/card_jellyfin.png"
    li.setArt({"thumb": card, "landscape": card, "fanart": ""})
    li.getVideoInfoTag().setPlot("Your own movies and shows, played straight from your Jellyfin server.")
    li.setProperty("IsPlayable", "false")
    return [(url(action="jellyfin_connect"), li, False)]


def src_surprise(p):
    from . import surprise
    return add_titles(surprise.picks(p.get("part", "random"), int(p.get("seed") or 0)))


SOURCES = {
    "surprise": src_surprise,
    "trending": src_trending, "list": src_list, "genre": src_genre, "service": src_service,
    "trakt_watchlist": src_trakt_watchlist, "trakt_recs": src_trakt_recs,
    "trakt_playback": src_trakt_playback, "continue": src_continue, "trakt_calendar": src_trakt_calendar, "signin": src_signin,
    "jf_continue": src_jf_first, "jf_movies": src_jf_movies, "jf_shows": src_jf_shows, "jf_connect": src_jf_connect,
}


# ---------------------------------------------------------------- info page

def details_item(media, tmdb_id):
    d = tmdb.details(media, tmdb_id)
    path, li, _ = title_item(d, media)
    tag = li.getVideoInfoTag()
    tag.setTagLine(d.get("tagline") or "")
    cert = tmdb.certification(media, d)
    if cert:
        tag.setMpaa(cert)
    if media == "tv" and d.get("episode_run_time"):
        tag.setDuration(int(d["episode_run_time"][0]) * 60)
    crew = (d.get("credits") or {}).get("crew", [])
    tag.setDirectors([c["name"] for c in crew if c.get("job") == "Director"][:3])
    tag.setStudios([c["name"] for c in (d.get("production_companies") or d.get("networks") or [])][:3])
    cast = (d.get("credits") or {}).get("cast", [])[:20]
    tag.setCast([xbmc.Actor(c["name"], c.get("character", ""), i, tmdb.art(c.get("profile_path"), "profile"))
                 for i, c in enumerate(cast)])
    key = tmdb.trailer_key(d)
    if key:
        tag.setTrailer(f"plugin://plugin.video.youtube/play/?video_id={key}")
    art = {"clearlogo": tmdb.best_logo(d)}
    li.setArt(art)
    names = tmdb.where_to_watch(d)
    mine = [s["name"] for s in _dedupe([services.match_provider(n) for n in names]) if s]
    li.setProperty("providers", ", ".join(mine))
    li.setProperty("providers_all", ", ".join(names))
    if trakt.authed():
        try:
            wl = trakt.watchlist_ids()
            li.setProperty("in_watchlist", "true" if int(tmdb_id) in wl[media] else "false")
        except HTTPError as e:
            log(f"watchlist lookup failed: {e}")
    if media == "tv":
        li.setProperty("seasons", str(d.get("number_of_seasons") or ""))
    return [(path, li, False)]


def watch_options(media, d):
    """(services the customer has, other known services carrying it, note when there are none)."""
    names = tmdb.where_to_watch(d)
    carrying = _dedupe([services.match_provider(n, services.all_services()) for n in names])
    enabled = {s["key"] for s in services.enabled()}
    installed = services.installed_packages()
    # "yours" = chosen in settings, or its app is already on this box
    have = [s for s in carrying if s["key"] in enabled or services.installed_package(s, installed)]
    # apps already on the box first: one click and it plays
    have.sort(key=lambda s: 0 if services.installed_package(s, installed) else 1)
    other = [s for s in carrying if s not in have]
    note = ""
    if not have and not other:
        rel = d.get("release_date") or d.get("first_air_date") or ""
        if rel and rel > time.strftime("%Y-%m-%d"):
            try:
                note = "Coming " + time.strftime("%B %d, %Y", time.strptime(rel, "%Y-%m-%d")).replace(" 0", " ")
            except ValueError:
                note = "Coming soon"
        elif media == "movie" and rel and rel >= time.strftime("%Y-%m-%d", time.localtime(time.time() - 75 * 86400)):
            note = "In theaters now. Not streaming yet."
        else:
            note = "Not streaming in your region yet"
    # Free apps already on the box that can open a title by name (Tubi, Pluto TV): TMDb's provider
    # data often misses them (e.g. Scrooged on Pluto), so offer them as "Try" tiles after the rest.
    if installed and not note.startswith(("Coming", "In theaters")):
        for svc in services.all_services():
            if (svc.get("free") and svc.get("deeplink") and svc not in carrying
                    and services.installed_package(svc, installed)):
                have.append(dict(svc, _try=True))
        if have:
            note = ""
    return have, other, note


def info_counts(media, tmdb_id):
    """How many items each info-page row will have (the skin hides empty rows with these)."""
    d = tmdb.details(media, tmdb_id)
    have, other, note = watch_options(media, d)
    if note:
        from . import jellyfin
        if jellyfin.find(media, tmdb_id):
            note = ""  # it's in their own library, so there is somewhere to watch it
    from . import jellyfin
    return {
        "providers": len(have) + len(other) + (1 if jellyfin.find(media, tmdb_id) else 0),
        "watch_note": note,
        "cast": len((d.get("credits") or {}).get("cast", [])),
        "similar": len((d.get("recommendations") or {}).get("results", [])),
        "seasons": len(d.get("seasons", [])) if media == "tv" else 0,
    }


def _dedupe(seq):
    out = []
    for s in seq:
        if s and s not in out:
            out.append(s)
    return out


def provider_items(media, tmdb_id):
    """Services the customer has first (open the app), then the others carrying it (sign up)."""
    d = tmdb.details(media, tmdb_id)
    have, other, _ = watch_options(media, d)
    out = []
    from . import jellyfin
    jf = jellyfin.find(media, tmdb_id)
    if jf:
        li = xbmcgui.ListItem(label="Your library", offscreen=True)
        li.setProperty("tile_color", "FF8F6E22")  # accent_dim: our own, not a service colour
        li.setProperty("badge", "Play" if media == "movie" else "Play next episode")
        li.setProperty("IsPlayable", "false")
        out.append((url(action="jellyfin_play", item=jf), li, False))
    for s, locked in [(s, False) for s in have] + [(s, True) for s in other]:
        li = xbmcgui.ListItem(label=s["name"], offscreen=True)
        li.setProperty("tile_color", s.get("color", "FF221D16") if not locked else "FF1C1813")
        li.setProperty("badge", ("Free" if s.get("free") else "Sign up") if locked else ("Try" if s.get("_try") else ""))
        li.setProperty("IsPlayable", "false")
        params = {"action": "launch", "svc": s["key"], "type": media, "id": tmdb_id}
        if locked:
            params["signup"] = "1"
        out.append((url(**params), li, False))
    return out


def app_items():
    out = []
    for s in services.enabled():
        li = xbmcgui.ListItem(label=s["name"], offscreen=True)
        li.setProperty("tile_color", s.get("color", "FF221D16"))
        li.setProperty("IsPlayable", "false")
        out.append((url(action="launch", svc=s["key"]), li, False))
    return out


def cast_items(media, tmdb_id):
    d = tmdb.details(media, tmdb_id)
    out = []
    for c in (d.get("credits") or {}).get("cast", [])[:25]:
        li = xbmcgui.ListItem(label=c["name"], label2=c.get("character", ""), offscreen=True)
        li.setArt({"thumb": tmdb.art(c.get("profile_path"), "profile")})
        li.setProperty("IsPlayable", "false")
        out.append((url(action="person", name=c["name"], person=c.get("id")), li, False))
    return out


def similar_items(media, tmdb_id):
    d = tmdb.details(media, tmdb_id)
    return add_titles((d.get("recommendations") or {}).get("results", []), media)


def season_items(tv_id):
    d = tmdb.details("tv", tv_id)
    out = []
    for s in d.get("seasons", []):
        if s.get("season_number", 0) == 0 and len(d.get("seasons", [])) > 1:
            continue  # hide "Specials" unless it's all there is
        li = xbmcgui.ListItem(label=s.get("name") or f"Season {s['season_number']}", offscreen=True)
        li.setArt({"poster": tmdb.art(s.get("poster_path") or d.get("poster_path"), "poster")})
        tag = li.getVideoInfoTag()
        tag.setMediaType("season")
        tag.setSeason(int(s["season_number"]))
        tag.setPlot(clean_text(s.get("overview")))
        li.setProperty("IsPlayable", "false")
        out.append((url(action="rail", id=tv_id, season=s["season_number"]), li, False))
    return out
