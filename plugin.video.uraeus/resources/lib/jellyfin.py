"""Jellyfin: the customer's own library, played inside Kodi.

  - Find the server: LAN auto-discovery (UDP 7359, "who is JellyfinServer?") or a typed address.
  - Sign in with Quick Connect: no password typed on the TV. The box shows a code (plus a QR
    code and short link to the server's Quick Connect page, per the link rule); the customer
    approves it from the Jellyfin app or web on their phone.
  - Match titles by TMDb id (Jellyfin's ProviderIds.Tmdb) to show "Play from your library".
  - Report playback progress back to Jellyfin, and feed Jellyfin's resume list into
    Continue watching.

Plain HTTP + JSON on urllib, so it runs the same on Android and LibreELEC. Uses direct play
(the original file); Kodi decodes everything Jellyfin stores on these boxes.
"""
import json
import os
import re
import socket
import time
import urllib.parse
import urllib.request
import uuid

from . import cache
from .common import ADDON, PROFILE, HTTPError, http, log

STATE = os.path.join(PROFILE, "jellyfin.json")  # {"server", "token", "user_id", "user", "name"}
CLIENT = "Uraeus"
TICKS = 10_000_000  # Jellyfin time unit: 100 ns


# ---------------------------------------------------------------- state

def state():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save(s):
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(s, f)


def connected():
    s = state()
    return bool(s.get("server") and s.get("token") and s.get("user_id"))


def device_id():
    s = state()
    if not s.get("device_id"):
        s["device_id"] = "uraeus-" + uuid.uuid4().hex[:16]
        _save(s)
    return s["device_id"]


def _auth_header(token=None):
    parts = [f'Client="{CLIENT}"', 'Device="Uraeus box"', f'DeviceId="{device_id()}"',
             f'Version="{ADDON.getAddonInfo("version")}"']
    if token:
        parts.append(f'Token="{token}"')
    return {"Authorization": "MediaBrowser " + ", ".join(parts)}


_DOWN = "jellyfin:unreachable"  # rows and title pages stop asking for 30 s


def try_again():
    """The customer pressed something: ask the server itself, not what we remember."""
    cache.delete_prefix(_DOWN)


def answers(server, timeout=2.5):
    """Whether anything listens at the server's address. A computer that is off or asleep never
    replies, and each real request would then wait out its full timeout, several times over."""
    u = urllib.parse.urlsplit(server)
    try:
        port = u.port or (443 if u.scheme == "https" else 80)
        socket.create_connection((u.hostname, port), timeout).close()
        return True
    except (OSError, ValueError):
        return False


AWAY = "Can't reach your Jellyfin server. Is it on?"


def problem(e):
    """What to tell the customer about a failed call."""
    return AWAY if e.status == 0 else f"Jellyfin error: {e}"


def _req(method, path, server=None, token=None, **kw):
    s = state()
    server = (server or s.get("server", "")).rstrip("/")
    if cache.get(_DOWN):
        raise HTTPError(0, "Jellyfin unreachable a moment ago")
    if not answers(server):
        cache.put(_DOWN, True, 30)
        raise HTTPError(0, "Jellyfin server unreachable")
    token = token if token is not None else s.get("token")
    kw.setdefault("timeout", 10)
    return http(method, server + path, headers=_auth_header(token), **kw)[1]


# ---------------------------------------------------------------- finding the server

def discover(timeout=2.0):
    """Jellyfin servers that answer the LAN broadcast: [{"Address", "Name", "Id"}]."""
    found = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(0.5)
        sock.sendto(b"who is JellyfinServer?", ("255.255.255.255", 7359))
        end = time.time() + timeout
        while time.time() < end:
            try:
                data, _ = sock.recvfrom(4096)
            except socket.timeout:
                continue
            try:
                info = json.loads(data.decode("utf-8"))
                if info.get("Address"):
                    found[info.get("Id") or info["Address"]] = info
            except ValueError:
                pass
    except OSError as e:
        log(f"jellyfin discovery failed: {e}")
    finally:
        sock.close()
    return list(found.values())


def normalise(address):
    a = address.strip().rstrip("/")
    if "://" not in a:
        a = "http://" + a
    if a.count(":") == 1:  # no port given: Jellyfin's default
        a += ":8096"
    return a


def server_info(server):
    """Public info (name, version) or raises HTTPError: checks the address really is Jellyfin."""
    return http("GET", server.rstrip("/") + "/System/Info/Public", timeout=6)[1]


# ---------------------------------------------------------------- Quick Connect

def quick_connect_enabled(server):
    try:
        return bool(_req("GET", "/QuickConnect/Enabled", server=server, token=""))
    except HTTPError:
        return False


def quick_connect_start(server):
    """{"Secret", "Code", ...}"""
    return _req("POST", "/QuickConnect/Initiate", server=server, token="")


def quick_connect_poll(server, secret):
    """True once the customer approved the code on their phone."""
    r = _req("GET", "/QuickConnect/Connect", server=server, token="", params={"secret": secret})
    return bool(r and r.get("Authenticated"))


def quick_connect_finish(server, secret, server_name=""):
    r = _req("POST", "/Users/AuthenticateWithQuickConnect", server=server, token="",
             body={"Secret": secret})
    s = state()
    s.update(server=server, token=r["AccessToken"], user_id=r["User"]["Id"],
             user=r["User"].get("Name", ""), name=server_name)
    _save(s)
    cache.delete_prefix("jf:")
    return s


def sign_out():
    s = state()
    if s.get("token"):
        try:
            _req("POST", "/Sessions/Logout")
        except HTTPError:
            pass
    _save({"device_id": s.get("device_id")} if s.get("device_id") else {})
    cache.delete_prefix("jf:")


# ---------------------------------------------------------------- library

def rescan():
    """Ask the server to scan its folders for new files (needs an admin account)."""
    _req("POST", "/Library/Refresh")
    cache.delete_prefix("jf:")


def _tmdb_map(kind):
    """{tmdb id (str): jellyfin item id} for Movie or Series, cached 15 minutes."""
    ck = f"jf:map:{kind}"
    hit = cache.get(ck)
    if hit is not None:
        return hit
    s = state()
    res = _req("GET", f"/Users/{s['user_id']}/Items", params={
        "Recursive": "true", "IncludeItemTypes": kind, "Fields": "ProviderIds",
        "EnableImages": "false", "EnableUserData": "false"})
    out = {}
    for it in (res or {}).get("Items", []):
        t = (it.get("ProviderIds") or {}).get("Tmdb")
        if t:
            out[str(t)] = it["Id"]
    cache.put(ck, out, 900)
    return out


def find(media, tmdb_id):
    """Jellyfin item id for a TMDb movie/show, or None."""
    if not connected():
        return None
    try:
        return _tmdb_map("Movie" if media == "movie" else "Series").get(str(tmdb_id))
    except HTTPError as e:
        log(f"jellyfin lookup failed: {e}")
        return None


def next_episode(series_id):
    """The episode to play for a show: next up, else the first episode."""
    s = state()
    r = _req("GET", "/Shows/NextUp", params={"UserId": s["user_id"], "SeriesId": series_id, "Limit": 1})
    items = (r or {}).get("Items") or []
    if items:
        return items[0]
    r = _req("GET", f"/Shows/{series_id}/Episodes", params={"UserId": s["user_id"], "Limit": 1})
    items = (r or {}).get("Items") or []
    return items[0] if items else None


def item(item_id):
    s = state()
    return _req("GET", f"/Users/{s['user_id']}/Items/{item_id}")


def resume_items(limit=20):
    """Jellyfin's 'Continue watching' (movies and episodes with progress)."""
    s = state()
    r = _req("GET", f"/Users/{s['user_id']}/Items/Resume", params={
        "Limit": limit, "Fields": _LIST_FIELDS, "MediaTypes": "Video"})
    return (r or {}).get("Items") or []


_LIST_FIELDS = "Overview,ProviderIds,ProductionYear,Genres,OfficialRating,CommunityRating"


def library(kind, limit=300):
    """Every Movie or Series on the server, A to Z, for the Library tab (cached 5 minutes)."""
    ck = f"jf:lib:{kind}"
    hit = cache.get(ck)
    if hit is not None:
        return hit
    s = state()
    r = _req("GET", f"/Users/{s['user_id']}/Items", params={
        "Recursive": "true", "IncludeItemTypes": kind, "SortBy": "SortName", "SortOrder": "Ascending",
        "Fields": _LIST_FIELDS, "Limit": limit, "EnableUserData": "true"})
    out = (r or {}).get("Items") or []
    cache.put(ck, out, 300)
    return out


def next_up(limit=20):
    """The next unwatched episode of each show in progress."""
    s = state()
    r = _req("GET", "/Shows/NextUp", params={"UserId": s["user_id"], "Limit": limit, "Fields": _LIST_FIELDS})
    return (r or {}).get("Items") or []


def episodes(series_id):
    """All episodes of a show, in season order, with watched state."""
    s = state()
    r = _req("GET", f"/Shows/{series_id}/Episodes", params={"UserId": s["user_id"], "Fields": "Overview,ProviderIds"})
    return (r or {}).get("Items") or []


def segments(item_id):
    """Marked parts of a video (Intro, Outro...). Empty unless the server has a plugin that finds
    them; servers before 10.10 don't have the call at all."""
    try:
        return (_req("GET", f"/MediaSegments/{item_id}") or {}).get("Items") or []
    except HTTPError:
        return []


def trickplay(it):
    """How the preview pictures of an item() are laid out, or None if the server made none."""
    sizes = {}
    for by_width in (it.get("Trickplay") or {}).values():
        sizes.update(by_width)
    return sizes[min(sizes, key=lambda w: abs(int(w) - 320))] if sizes else None


def trickplay_sheet(item_id, width, n):
    """One sheet of preview pictures, as JPEG bytes."""
    s = state()
    req = urllib.request.Request(f"{s['server'].rstrip('/')}/Videos/{item_id}/Trickplay/{width}/{n}.jpg",
                                 headers=_auth_header(s["token"]))
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.read()


def stream_url(item_id):
    s = state()
    return f"{s['server']}/Videos/{item_id}/stream?static=true&api_key={s['token']}"


def item_id_from_url(url):
    """The item a stream_url() plays, or '' for anything else. Read from the playing file itself,
    so it is right for every episode of a queue, not just the first."""
    server = state().get("server")
    m = re.match(re.escape(server.rstrip("/")) + r"/Videos/([^/?]+)/stream", url) if server else None
    return m.group(1) if m else ""


def image_url(item_id, kind="Primary", width=None):
    u = f"{state().get('server', '')}/Items/{item_id}/Images/{kind}"
    return f"{u}?maxWidth={width}&quality=90" if width else u


# ---------------------------------------------------------------- playback reporting

def report(event, item_id, seconds, paused=False):
    """event: start | progress | stop. Never raises: reporting must not break playback."""
    path = {"start": "/Sessions/Playing", "progress": "/Sessions/Playing/Progress",
            "stop": "/Sessions/Playing/Stopped"}[event]
    try:
        _req("POST", path, body={"ItemId": item_id, "PositionTicks": int(seconds * TICKS),
                                 "IsPaused": paused, "PlayMethod": "DirectPlay", "CanSeek": True},
             timeout=4, retries=0)  # runs in the service loop: never stall it on a dead server
    except HTTPError as e:
        log(f"jellyfin {event} report failed: {e}")
