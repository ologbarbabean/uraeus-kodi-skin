"""Shared helpers: settings, logging, paths, HTTP, home-window properties."""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

ADDON = xbmcaddon.Addon("plugin.video.uraeus")
ADDON_ID = ADDON.getAddonInfo("id")
ADDON_PATH = xbmcvfs.translatePath(ADDON.getAddonInfo("path"))
PROFILE = xbmcvfs.translatePath(ADDON.getAddonInfo("profile"))
PLUGIN = "plugin://plugin.video.uraeus/"
HOME = xbmcgui.Window(10000)
PROP = "uraeus."
USER_AGENT = "Uraeus/" + ADDON.getAddonInfo("version")

os.makedirs(PROFILE, exist_ok=True)


def setting(key, default=""):
    v = ADDON.getSetting(key)
    return v if v != "" else default


def setting_bool(key):
    return ADDON.getSetting(key).lower() == "true"


def setting_int(key, default):
    try:
        return int(ADDON.getSetting(key))
    except ValueError:
        return default


def log(msg, level=xbmc.LOGINFO):
    if level == xbmc.LOGDEBUG and setting_bool("debug"):
        level = xbmc.LOGINFO
    xbmc.log(f"[{ADDON_ID}] {msg}", level)


def debug(msg):
    log(msg, xbmc.LOGDEBUG)


def notify(msg, title="Uraeus", ms=4000):
    xbmcgui.Dialog().notification(title, msg, os.path.join(ADDON_PATH, "resources", "media", "icon.png"), ms)


def url(**params):
    return PLUGIN + "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})


def home_get(key):
    return HOME.getProperty(PROP + key)


def home_set(key, value):
    if value is None or value == "":
        HOME.clearProperty(PROP + key)
    else:
        HOME.setProperty(PROP + key, str(value))


def is_android():
    return xbmc.getCondVisibility("System.Platform.Android")


def read_json(name, default=None):
    p = os.path.join(PROFILE, name)
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(name, data):
    p = os.path.join(PROFILE, name)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, p)


def data_file(name):
    with open(os.path.join(ADDON_PATH, "resources", "data", name), encoding="utf-8") as f:
        return json.load(f)


class HTTPError(Exception):
    def __init__(self, status, body=""):
        super().__init__(f"HTTP {status}")
        self.status = status
        self.body = body


def http(method, full_url, params=None, body=None, headers=None, timeout=15, retries=2):
    """Small JSON HTTP client on urllib (no extra Kodi dependencies)."""
    if params:
        full_url += ("&" if "?" in full_url else "?") + urllib.parse.urlencode(params)
    data = json.dumps(body).encode() if body is not None else None
    h = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if data is not None:
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    for attempt in range(retries + 1):
        req = urllib.request.Request(full_url, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                return r.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            if e.code == 429 and attempt < retries:
                wait = float(e.headers.get("Retry-After") or 1)
                time.sleep(min(wait, 10))
                continue
            raise HTTPError(e.code, raw)
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt < retries:
                time.sleep(1 + attempt)
                continue
            raise HTTPError(0, str(e))
