"""Streaming services: which the customer has, matching TMDb providers, launching apps."""
import re
import time

import xbmc
import xbmcgui
import xbmcvfs

from .common import data_file, is_android, log, notify, setting_bool

_ALL = None


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", s.lower().replace("+", "plus"))


def all_services():
    global _ALL
    if _ALL is None:
        _ALL = data_file("services.json")["services"]
    return _ALL


def enabled():
    return [s for s in all_services() if setting_bool("svc_" + s["key"])]


def by_key(key):
    for s in all_services():
        if s["key"] == key:
            return s
    return None


def match_provider(provider_name, pool=None):
    """TMDb provider name -> service dict (from pool, default: enabled services)."""
    n = _norm(provider_name)
    for s in (pool if pool is not None else enabled()):
        for m in s["match"]:
            if n == m or n.startswith(m):
                return s
    return None


def provider_ids(svc, catalog):
    """TMDb provider ids for a service given providers_catalog() (name -> id)."""
    return [str(pid) for name, pid in catalog.items() if match_provider(name, [svc])]


_INSTALLED = (0, None)


def installed_packages(max_age=60):
    """Android only: package names of installed apps (via Kodi's androidapp:// source).

    Platform seam: returns None where apps can't be listed (LibreELEC/desktop), and callers
    then fall back to the customer's chosen services only. Cached for max_age seconds.
    """
    global _INSTALLED
    if not is_android():
        return None
    if _INSTALLED[1] is not None and time.time() - _INSTALLED[0] < max_age:
        return _INSTALLED[1]
    # each plugin call is a new Python process, so also keep the list on disk: listing apps
    # takes about a second on a TV box and a title page asks for it several times at once
    from . import cache
    try:
        disk = cache.get("android_apps")
    except Exception:
        disk = None
    if disk is not None and max_age > 0:
        _INSTALLED = (time.time(), set(disk))
        return _INSTALLED[1]
    try:
        dirs, files = xbmcvfs.listdir("androidapp://sources/apps/")
        names = {f.rsplit(".", 1)[0] if f.endswith(".png") else f for f in dirs + files}
        log(f"android apps visible to Kodi: {len(names)}")
        _INSTALLED = (time.time(), names)
        try:
            cache.put("android_apps", sorted(names), max(max_age, 300))
        except Exception:
            pass
        return names
    except Exception as e:  # noqa: Kodi raises various errors here
        log(f"listing android apps failed: {e}")
        return None


def packages(svc):
    p = svc.get("android") or []
    return [p] if isinstance(p, str) else list(p)


def installed_package(svc, installed=None):
    """First of the service's packages that is installed, or None (None also if unknown)."""
    installed = installed_packages() if installed is None else installed
    if not installed:
        return None
    return next((p for p in packages(svc) if p in installed), None)


def slugify(title):
    s = re.sub(r"[^a-z0-9]+", "-", (title or "").lower().replace("&", "and").replace("'", ""))
    return s.strip("-")


def title_uri(svc, media, title, year=""):
    """URL that opens this title inside the service's app, or None (then the app opens on its home)."""
    from urllib.parse import quote
    tpl = (svc.get("deeplink") or {}).get(media)
    if not tpl or not title:
        return None
    return tpl.format(q=quote(title), slug=slugify(title), year=year or "")


# Intent.FLAG_ACTIVITY_NEW_TASK | FLAG_ACTIVITY_MULTIPLE_TASK
_TASK_FLAGS = 0x10000000 | 0x08000000


def launch(svc, uri=None, ask=True, need=None, own_task=False):
    """Open the service's app (TV or phone/tablet build). If it isn't installed, open its Play Store page.

    need: what to tell the customer when the app is missing (default: get the app and sign in). own_task: open it in a task of its own, so when it
    closes Android goes back to Kodi even if the app was already open in the background."""
    pkgs = packages(svc)
    from .common import home_get
    if home_get("trailer.active"):  # stop a trailer before switching apps
        xbmc.Player().stop()
    if not is_android():
        notify(f"Would open {svc['name']} ({', '.join(pkgs)}) — app launching works on the Android box.")
        return False
    installed = installed_packages()
    pkg = installed_package(svc, installed)
    if installed is not None and pkg is None:
        name = svc["name"]
        if ask and need:
            if not xbmcgui.Dialog().yesno(name, need, nolabel="Not now", yeslabel="Get the app"):
                return False
        elif ask:
            msg = f"To watch this, get the {name} app and sign in with your {name} account."
            if svc.get("signup"):
                from . import linkdialog
                msg += "[CR]No account yet? Sign up on your phone:"
                if linkdialog.ask(f"Watch on {name}", msg, svc["signup"], ["Get the app", "Not now"]) != 0:
                    return False
            elif not xbmcgui.Dialog().yesno(f"Watch on {name}", msg, nolabel="Not now", yeslabel="Get the app"):
                return False
        # touch devices (phones/tablets) want the mobile build, TV boxes the TV build
        store_pkg = pkgs[-1] if xbmc.getCondVisibility("Skin.HasSetting(touch_mode)") else pkgs[0]
        xbmc.executebuiltin(f'StartAndroidActivity("com.android.vending","android.intent.action.VIEW","",'
                            f'"market://details?id={store_pkg}")')
        return False
    pkg = pkg or pkgs[0]
    if uri and own_task:
        xbmc.executebuiltin(f'StartAndroidActivity("{pkg}","android.intent.action.VIEW","","{uri}","{_TASK_FLAGS}")')
    elif uri:
        xbmc.executebuiltin(f'StartAndroidActivity("{pkg}","android.intent.action.VIEW","","{uri}")')
    else:
        xbmc.executebuiltin(f'StartAndroidActivity("{pkg}")')
    return True


def suggest_signup(svc, uri=None):
    """Title is on a service the customer hasn't set up: explain, offer the app or 'I have it'."""
    name = svc["name"]
    buttons = ["Get the app", "Not now", f"I have {name}"]
    body = f"This is streaming on {name}, which isn't set up on this box yet."
    if svc.get("free"):
        body += f"[CR]{name} is free (with ads). Just get the app."
    if svc.get("signup"):
        from . import linkdialog
        if not svc.get("free"):
            body += "[CR]No account? Sign up on your phone:"
        r = linkdialog.ask(f"Watch on {name}", body, svc["signup"], buttons)
    else:
        # yesnocustom: 1 = yes, 0 = no, 2 = custom, -1 = cancelled
        r = {1: 0, 0: 1, 2: 2}.get(xbmcgui.Dialog().yesnocustom(
            f"Watch on {name}", body, customlabel=buttons[2], nolabel=buttons[1], yeslabel=buttons[0]), -1)
    if r == 2:
        import xbmcaddon
        xbmcaddon.Addon().setSettingBool("svc_" + svc["key"], True)
        notify(f"{name} added to your services")
    if r in (0, 2):
        launch(svc, uri=uri, ask=False)  # they already chose; no second dialog
