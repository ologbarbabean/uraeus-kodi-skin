"""Row sets for each home tab, published to Window(Home) properties for the skin.

The skin has 10 slots per tab: uraeus.row.N.path|label|style
A row is just a plugin path, so adding a new kind of row = a new 'src' in listing.py.
"""
import time

import xbmc

from . import services, tmdb, trakt
from .common import home_get, home_set, url

SLOTS = 10
TABS = ("home", "movies", "tv", "mylist", "library")


def _row(label, style="poster", **params):
    return {"label": label, "style": style, "params": params}


def _service_rows(media=None):
    out = []
    for s in services.enabled():
        if not s["match"]:
            continue
        label = f"Popular on {s['name']}"
        out.append(_row(label, src="service", svc=s["key"], media=media or "mixed"))
    return out


def rows_for(tab):
    signed_in = trakt.authed()
    from . import jellyfin
    progress = signed_in or jellyfin.connected()  # something can feed Continue watching
    r = []
    if tab == "library":
        # the customer's own Jellyfin, a closed space: nothing from TMDb or the streaming services
        if not jellyfin.connected():
            return [_row("Your library", "landscape", src="jf_connect")]
        return [_row("Continue watching", "landscape", src="jf_continue"),
                _row("Movies", src="jf_movies", media="movie"),
                _row("TV shows", src="jf_shows", media="tv")]
    if tab == "home":
        if progress:
            r.append(_row("Continue watching", "landscape", src="continue"))
        r.append(_row("Trending this week", src="trending", media="all"))
        r += _service_rows()
        if signed_in:
            r.append(_row("My List", src="trakt_watchlist", media="mixed"))
            r.append(_row("Recommended for you", src="trakt_recs", media="movie"))
        r.append(_row("Top rated movies", src="list", media="movie", kind="top_rated"))
        r.append(_row("Top rated shows", src="list", media="tv", kind="top_rated"))
    elif tab == "movies":
        r.append(_row("Trending movies", src="trending", media="movie"))
        r.append(_row("In theaters", src="list", media="movie", kind="now_playing"))
        r.append(_row("Coming soon", src="list", media="movie", kind="upcoming"))
        r += _service_rows("movie")
        r.append(_row("Popular movies", src="list", media="movie", kind="popular"))
        r.append(_row("Top rated", src="list", media="movie", kind="top_rated"))
        for gid, name in ((28, "Action"), (35, "Comedy"), (27, "Horror"), (878, "Sci-Fi")):
            r.append(_row(name, src="genre", media="movie", genre=gid))
    elif tab == "tv":
        if signed_in:
            r.append(_row("New episodes from your shows", "landscape", src="trakt_calendar"))
        r.append(_row("Trending shows", src="trending", media="tv"))
        r.append(_row("On the air", src="list", media="tv", kind="on_the_air"))
        r += _service_rows("tv")
        r.append(_row("Popular shows", src="list", media="tv", kind="popular"))
        r.append(_row("Top rated", src="list", media="tv", kind="top_rated"))
        for gid, name in ((18, "Drama"), (35, "Comedy"), (80, "Crime")):
            r.append(_row(name, src="genre", media="tv", genre=gid))
    elif tab == "mylist":
        if progress:
            r.append(_row("Continue watching", "landscape", src="continue"))
        if signed_in:
            r.append(_row("Movies on my list", src="trakt_watchlist", media="movie"))
            r.append(_row("Shows on my list", src="trakt_watchlist", media="tv"))
            r.append(_row("Recommended movies", src="trakt_recs", media="movie"))
            r.append(_row("Recommended shows", src="trakt_recs", media="tv"))
        else:
            r.append(_row("Sign in to Trakt to build your list", "landscape", src="signin"))
    return r[:SLOTS]


def publish(tab=None, bump=False):
    """Write the rows for `tab` into the slots the skin reads."""
    tab = tab if tab in TABS else (home_get("tab") or "home")
    token = home_get("reload") or str(int(time.time()))
    if bump:
        token = str(int(time.time()))
    home_set("reload", token)
    # no TMDb key -> the skin shows a "finish setup" panel instead of empty rows
    # (the Library tab is the customer's Jellyfin only, so it needs no TMDb key)
    ready = tmdb.configured() or tab == "library"
    home_set("setup_needed", "" if ready else "true")
    rows = rows_for(tab) if ready else []
    for i in range(1, SLOTS + 1):
        if i <= len(rows):
            row = rows[i - 1]
            home_set(f"row.{i}.label", row["label"])
            home_set(f"row.{i}.style", row["style"])
            path = url(action="list", r=token, slot=i, **row["params"])
            if home_get(f"row.{i}.path") != path:  # the same path isn't loaded again, so an
                home_set(f"row.{i}.empty", "")     # empty row would come back as a bare title
            home_set(f"row.{i}.path", path)
        else:
            for k in ("label", "style", "path", "empty"):
                home_set(f"row.{i}.{k}", "")
    home_set("tab", tab)
    # Kodi applies <defaultcontrol> before the rows exist, so nothing ends up focused and
    # the hero stays blank until a key press. Focus the rows once they're published.
    if xbmc.getCondVisibility("Window.IsActive(home) + !Control.HasFocus(4000) + !Control.HasFocus(9000)"
                              " + !Control.HasFocus(4900) + !System.HasActiveModalDialog"):
        xbmc.executebuiltin("SetFocus(4000)")
