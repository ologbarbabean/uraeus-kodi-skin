"""Back goes one page at a time.

Kodi keeps one copy of each window in its history, so title -> cast member -> title used to drop
the first title, and "More like this" replaced the page it was opened from. The pages those jumps
leave are kept here as a small stack, and the skin sends Back to r_back while the stack has any
(Window(Home).Property(uraeus.nav)). With an empty stack Back is Kodi's own, which is instant.
"""
import json

import xbmc

from .common import home_get, home_set

INFO, SEARCH = 1100, 1101
PRE = ("title", "clearlogo", "fanart", "meta", "plot")  # what the page shows while details load
LIMIT = 20


def _load(key):
    try:
        return json.loads(home_get(key) or "null")
    except ValueError:
        return None


def _save(stack):
    home_set("nav", json.dumps(stack[-LIMIT:]) if stack else "")


def clear():
    _save([])
    home_set("nav_under", "")


def active(window):
    return xbmc.getCondVisibility(f"Window.IsActive({window})")


def _here(window):
    """The page being left, with the card that has focus."""
    focus = xbmc.getInfoLabel("System.CurrentControlId")
    at = {"w": window, "focus": focus, "pos": xbmc.getInfoLabel(f"Container({focus}).CurrentItem")}
    if window == SEARCH:
        return dict(at, query=home_get("search.query"), person=home_get("search.person"))
    item = "Container(100).ListItem."
    now = {"title": xbmc.getInfoLabel(item + "Title"), "clearlogo": xbmc.getInfoLabel(item + "Art(clearlogo)"),
           "fanart": xbmc.getInfoLabel(item + "Art(fanart)"), "plot": xbmc.getInfoLabel(item + "Plot")}
    return dict(at, type=home_get("info.type"), id=home_get("info.id"), pre=now)


def leave(target):
    """Call before opening `target` (INFO or SEARCH) and before its properties change."""
    stack = _load("nav") or []
    if active(INFO):
        under = _load("nav_under")  # search results Kodi would have gone back to by itself
        if target == SEARCH and under:
            stack.append(under)
            home_set("nav_under", "")
        stack.append(_here(INFO))
    elif active(SEARCH):
        if target == INFO and stack:
            stack.append(_here(SEARCH))
        elif target == INFO:
            home_set("nav_under", json.dumps(_here(SEARCH)))  # Kodi's own Back works for this one
    else:
        return clear()
    _save(stack)


def pop():
    stack = _load("nav") or []
    page = stack.pop() if stack else None
    _save(stack)
    return page


def rewind(*lists):
    """Put lists back on their first card: Kodi keeps the old position when the cards change."""
    for c in lists:
        n = xbmc.getInfoLabel(f"Container({c}).CurrentItem")
        if n.isdigit() and int(n) > 1:
            xbmc.executebuiltin(f"Control.Move({c},{1 - int(n)})")


def refocus(page, default):
    """Back on a page: return to the card that was open, unless the customer already moved."""
    focus, pos = page.get("focus") or "", page.get("pos") or ""
    if not focus.isdigit() or focus == default or not active(page["w"]):
        return
    wait = f"Integer.IsGreater(Container({focus}).NumItems,0) + !Container({focus}).IsUpdating"
    start = xbmc.getInfoLabel("System.CurrentControlId")
    for _ in range(60):  # until this title's own rows are being filled, not the last title's
        if page["w"] == SEARCH or home_get("info.ready"):
            break
        xbmc.sleep(100)
    xbmc.sleep(400)  # let the lists notice their new content
    for _ in range(60):
        if not pos.isdigit() or xbmc.getCondVisibility(wait):
            break
        xbmc.sleep(100)
        if not active(page["w"]) or xbmc.getInfoLabel("System.CurrentControlId") != start:
            return
    xbmc.executebuiltin(f"SetFocus({focus},{int(pos) - 1},absolute)" if pos.isdigit() else f"SetFocus({focus})")
