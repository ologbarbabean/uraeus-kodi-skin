"""Your player: hand "Play" to another video add-on the customer installed.

Uraeus doesn't ship any player. In Uraeus settings > Player the customer picks one of the library
clients on the shortlist in resources/data/players.json (Plex, Emby; Jellyfin is built in) that is
installed on their box. The title page then shows a Play button, and episodes get a
"Play with ..." choice.
Every box gets the same picker (no developer mode). To add a player, add it to players.json.

A players.json entry can carry play links ("movie", "episode"), which are templates. These placeholders are filled in (URL-encoded) for each title:
  {tmdb}  {imdb}  {tvdb}  {type} (movie | tv)  {title}  {year}  {season}  {episode}  {showname}
With no link for a kind of title, Play just opens the chosen add-on so its own search can be used.
"""
import json
import urllib.parse

import xbmc
import xbmcgui

from . import tmdb
from .common import ADDON, data_file, home_set, log, notify, setting

SELF = "plugin.video.uraeus"


def chosen():
    return setting("player_addon").strip()


def shortlist():
    try:
        return {p["id"]: p for p in data_file("players.json")["players"]}
    except (OSError, ValueError, KeyError, TypeError) as e:
        log(f"players.json not readable: {e}")
        return {}


def publish_state():
    """The skin shows the Play button while this is set."""
    aid = chosen()
    if aid and (aid not in shortlist() or not xbmc.getCondVisibility(f"System.HasAddon({aid})")):
        aid = ""  # removed, or no longer on the shortlist
    home_set("player.name", setting("player_name") if aid else "")


def _video_addons():
    """Installed players the customer may choose: those on the shortlist."""
    res = json.loads(xbmc.executeJSONRPC(json.dumps({
        "jsonrpc": "2.0", "id": 1, "method": "Addons.GetAddons",
        "params": {"type": "xbmc.python.pluginsource", "content": "video", "enabled": True,
                   "properties": ["name"]}})))
    out = [(a["addonid"], a.get("name") or a["addonid"])
           for a in (res.get("result") or {}).get("addons", []) if a["addonid"] != SELF]
    short = shortlist()
    out = [(aid, short[aid].get("name") or name) for aid, name in out if aid in short]
    return sorted(out, key=lambda a: a[1].lower())


def choose():
    addons = _video_addons()
    if not addons and not chosen():
        names = ", ".join(p.get("name", aid) for aid, p in shortlist().items())
        return xbmcgui.Dialog().ok("Player", "No supported player is installed on this box."
                                   f"[CR]Uraeus can hand Play to: {names}.")
    labels = ["None (use the streaming apps)"] + [f"{name}  ({aid})" for aid, name in addons]
    cur = chosen()
    pre = next((i + 1 for i, (aid, _) in enumerate(addons) if aid == cur), 0)
    i = xbmcgui.Dialog().select("Play titles with", labels, preselect=pre)
    if i < 0:
        return
    if i == 0:
        ADDON.setSetting("player_addon", "")
        ADDON.setSetting("player_name", "")
        notify("Play uses the streaming apps")
    else:
        aid, name = addons[i - 1]
        ADDON.setSetting("player_addon", aid)
        ADDON.setSetting("player_name", name)
        notify(f"Play now uses {name}")
    publish_state()


def _values(media, tmdb_id, season=None, episode=None):
    d = tmdb.details(media, tmdb_id)
    ext = d.get("external_ids") or {}
    title = d.get("title") or d.get("name") or ""
    date = d.get("release_date") or d.get("first_air_date") or ""
    v = {"tmdb": str(tmdb_id), "imdb": ext.get("imdb_id") or d.get("imdb_id") or "",
         "tvdb": str(ext.get("tvdb_id") or ""), "type": media, "title": title, "year": date[:4],
         "season": str(season or ""), "episode": str(episode or ""), "showname": title if media == "tv" else ""}
    return {k: urllib.parse.quote(v_, safe="") for k, v_ in v.items()}


def _next_episode(tmdb_id):
    """Where to carry on: Trakt's next episode when signed in, else S1E1."""
    from . import trakt
    if trakt.authed():
        try:
            imdb = (tmdb.details("tv", tmdb_id).get("external_ids") or {}).get("imdb_id")
            if imdb:
                nxt = (trakt.api("GET", f"/shows/{imdb}/progress/watched") or {}).get("next_episode")
                if nxt:
                    return nxt["season"], nxt["number"]
        except Exception as e:
            log(f"player: no Trakt progress: {e}")
    return 1, 1


def play(media, tmdb_id, season=None, episode=None):
    aid = chosen()
    if not aid:
        return notify("Choose a player in Uraeus settings first")
    if not xbmc.getCondVisibility(f"System.HasAddon({aid})"):
        publish_state()
        return notify("Your player add-on isn't installed any more")
    if aid not in shortlist():
        return notify("That player isn't supported")
    if media == "tv" and not episode:
        season, episode = _next_episode(tmdb_id)
    kind = "movie" if media == "movie" else "episode"
    template = ((shortlist().get(aid) or {}).get(kind) or "").strip()
    if not template:
        # no play link given: open the add-on so its own search can be used
        return xbmc.executebuiltin(f"ActivateWindow(Videos,plugin://{aid}/,return)")
    try:
        link = template.format(**_values(media, tmdb_id, season, episode))
    except (KeyError, IndexError, ValueError) as e:
        log(f"player: bad play link {template!r}: {e}")
        return notify("This player's play link has a mistake")
    if not link.startswith("plugin://"):
        return notify("The play link must start with plugin://")
    from . import preview
    preview.release_mute()  # real content: never inherit a trailer mute
    log(f"player: {aid} for {media}:{tmdb_id} S{season}E{episode}")
    xbmc.executebuiltin(f"PlayMedia({link})")
