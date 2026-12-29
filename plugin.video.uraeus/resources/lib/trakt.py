"""Trakt API: device-code sign-in, lists, watchlist/history, scrobbling.

Sign-in follows Trakt's current rules (developer.trakt.tv, Nov 2026):
- every OAuth call goes to auth.trakt.tv; data calls stay on api.trakt.tv
- apps are identified by a public Client ID; new apps get no Client Secret, and none is sent
  unless an older app still has one (credentials.py / Advanced settings override)
- the device flow is protected with PKCE (S256): a copied Client ID can't be turned into tokens
- access tokens last 7 days; refresh tokens are single-use, so each refresh is saved at once
The customer only ever sees a code to enter on Trakt's activation page.
Tokens are stored in the add-on profile (trakt.json), never in settings.
"""
import base64
import hashlib
import secrets
import time

from . import cache
from .common import HTTPError, home_set, http, log, read_json, setting, write_json

BASE = "https://api.trakt.tv"
AUTH = "https://auth.trakt.tv"
TOKENS = "trakt.json"
REDIRECT = "urn:ietf:wg:oauth:2.0:oob"

# Uraeus's registered Trakt app. A Client ID is public by design (Trakt: "Your client_id is
# public"), so it ships in the add-on. Empty until the app is registered.
TRAKT_CLIENT_ID = ""


def _creds():
    """(client_id, client_secret or ''). Overrides: Advanced settings, then credentials.py."""
    cid, sec = setting("trakt_client_id").strip(), setting("trakt_client_secret").strip()
    if cid:
        return cid, sec
    try:
        from . import credentials  # noqa: git-ignored developer override
        cid = getattr(credentials, "TRAKT_CLIENT_ID", "")
        if cid:
            return cid, getattr(credentials, "TRAKT_CLIENT_SECRET", "")
    except ImportError:
        pass
    return TRAKT_CLIENT_ID, ""


def has_app():
    return bool(_creds()[0])


def _with_secret(body):
    """Legacy apps only: Trakt deprecated the secret for sign-in; never send an empty one."""
    sec = _creds()[1]
    if sec:
        body["client_secret"] = sec
    return body


def pkce_pair():
    """(code_verifier, code_challenge) for S256: 43-128 chars of A-Z a-z 0-9 -._~"""
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def tokens():
    return read_json(TOKENS, {}) or {}


def authed():
    return bool(tokens().get("access_token"))


def publish_state():
    """Mirror sign-in state to a home property the skin can read."""
    home_set("trakt.authed", "true" if authed() else "")
    home_set("trakt.user", tokens().get("username", ""))


def _headers(auth=True):
    cid, _ = _creds()
    h = {"trakt-api-version": "2", "trakt-api-key": cid}
    if auth:
        t = tokens()
        if t.get("access_token"):
            h["Authorization"] = "Bearer " + t["access_token"]
    return h


def _save(tok):
    tok["expires_at"] = int(tok.get("created_at", time.time())) + int(tok.get("expires_in", 0))
    old = tokens()
    if "username" in old:
        tok.setdefault("username", old["username"])
    write_json(TOKENS, tok)


def refresh_if_needed(force=False):
    """Swap the refresh token for new tokens when under a day is left (or forced after a 401)."""
    t = tokens()
    if not t.get("refresh_token"):
        return False
    if not force and t.get("expires_at", 0) - time.time() > 86400:
        return True
    cid, _ = _creds()
    try:
        _, new = http("POST", AUTH + "/oauth/token", retries=0, headers=_headers(auth=False),
                      body=_with_secret({"refresh_token": t["refresh_token"], "client_id": cid,
                                         "redirect_uri": REDIRECT, "grant_type": "refresh_token"}))
        _save(new)  # the old refresh token is dead now: save before anything else
        log("Trakt token refreshed")
        return True
    except HTTPError as e:
        log(f"Trakt refresh failed: {e} {e.body[:200]}")
        if e.status in (400, 401):  # invalid_grant: the customer has to sign in again
            write_json(TOKENS, {})
            publish_state()
        return False


_DOWN = "trakt:unreachable"


def api(method, path, body=None, params=None, auth=True):
    """One Trakt call. When Trakt can't be reached at all, further calls fail at once for a
    minute instead of each making a screen wait out its own timeout."""
    if cache.get(_DOWN):
        raise HTTPError(0, "Trakt unreachable a moment ago")

    def call():
        return http(method, BASE + path, params=params, body=body, headers=_headers(auth),
                    timeout=8, retries=1)[1]
    try:
        return call()
    except HTTPError as e:
        if e.status == 401 and auth and refresh_if_needed(force=True):
            return call()
        if e.status == 0:
            cache.put(_DOWN, True, 60)
        raise


# ---------------------------------------------------------------- device auth

def device_code():
    """Start sign-in. Returns Trakt's response plus our PKCE verifier (kept in memory only)."""
    cid, _ = _creds()
    verifier, challenge = pkce_pair()
    dc = http("POST", AUTH + "/oauth/device/code", headers=_headers(auth=False),
              body={"client_id": cid, "code_challenge": challenge, "code_challenge_method": "S256"})[1]
    dc["_verifier"] = verifier
    return dc


def poll_token(dc):
    """dc = device_code() result. Returns tokens dict, 'pending', 'slow', or raises HTTPError
    (404 invalid, 409 already used, 410 expired, 418 denied)."""
    cid, _ = _creds()
    try:
        status, tok = http("POST", AUTH + "/oauth/device/token", retries=0, headers=_headers(auth=False),
                           body=_with_secret({"code": dc["device_code"], "client_id": cid,
                                              "code_verifier": dc.get("_verifier", "")}))
    except HTTPError as e:
        if e.status == 400:
            return "pending"
        if e.status == 429:
            return "slow"
        raise
    if status == 200 and tok:
        _save(tok)
        try:
            me = api("GET", "/users/settings")
            t = tokens()
            t["username"] = me.get("user", {}).get("username", "")
            write_json(TOKENS, t)
        except HTTPError:
            pass
        publish_state()
        return tok
    return "pending"


def revoke():
    cid, _ = _creds()
    t = tokens()
    if t.get("access_token"):
        try:
            http("POST", AUTH + "/oauth/revoke", retries=0, headers=_headers(auth=False),
                 body=_with_secret({"token": t["access_token"], "client_id": cid}))
        except HTTPError as e:
            log(f"Trakt revoke: {e}")
    write_json(TOKENS, {})
    cache.delete_prefix("trakt:")
    publish_state()


# ---------------------------------------------------------------- reads (cached)

def _c(key, ttl, fn):
    return cache.cached("trakt:" + key, ttl, fn)


def playback(kind="movies"):
    return _c(f"playback:{kind}", 300, lambda: api("GET", f"/sync/playback/{kind}", params={"limit": 30}))


def show_progress(show):
    """Which episodes of a show were watched, specials included. show: IMDb or Trakt id."""
    return _c(f"progress:{show}", 60, lambda: api("GET", f"/shows/{show}/progress/watched",
                                                  params={"hidden": "false", "specials": "true", "count_specials": "false"}))


def watchlist(kind="movies"):
    return _c(f"watchlist:{kind}", 600, lambda: api("GET", f"/sync/watchlist/{kind}/added"))


def recommendations(kind="movies"):
    return _c(f"recs:{kind}", 3600, lambda: api("GET", f"/recommendations/{kind}",
                                                params={"ignore_collected": "true", "limit": 30}))


def calendar_shows(days=14):
    start = time.strftime("%Y-%m-%d")
    return _c(f"cal:{start}:{days}", 3600, lambda: api("GET", f"/calendars/my/shows/{start}/{days}"))


def watchlist_ids():
    """{'movie': set(tmdb ids), 'tv': set(tmdb ids)}"""
    out = {"movie": set(), "tv": set()}
    for kind, media in (("movies", "movie"), ("shows", "tv")):
        for it in watchlist(kind) or []:
            node = it.get("movie") or it.get("show") or {}
            tid = (node.get("ids") or {}).get("tmdb")
            if tid:
                out[media].add(int(tid))
    return out


# ---------------------------------------------------------------- writes

def _node(media, tmdb_id):
    return {("movies" if media == "movie" else "shows"): [{"ids": {"tmdb": int(tmdb_id)}}]}


def watchlist_add(media, tmdb_id):
    api("POST", "/sync/watchlist", body=_node(media, tmdb_id))
    cache.delete_prefix("trakt:watchlist")


def watchlist_remove(media, tmdb_id):
    api("POST", "/sync/watchlist/remove", body=_node(media, tmdb_id))
    cache.delete_prefix("trakt:watchlist")


def mark_watched(media, tmdb_id):
    api("POST", "/sync/history", body=_node(media, tmdb_id))
    cache.delete_prefix("trakt:playback")


def scrobble(action, body):
    """action: start|pause|stop. body: {'movie':{ids}} or {'episode':{ids}} + progress."""
    try:
        return api("POST", f"/scrobble/{action}", body=body)
    except HTTPError as e:
        if e.status != 422 or "progress_too_low" not in e.body:  # a few seconds watched: Trakt's call
            log(f"Trakt scrobble {action} failed: {e} {e.body[:120]}")
        return None
