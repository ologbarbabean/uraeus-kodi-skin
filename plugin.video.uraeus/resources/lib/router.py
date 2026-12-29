"""plugin:// entry point. Every skin row, button and setting action lands here."""
import sys
import time
import urllib.parse

import xbmc
import xbmcgui
import xbmcplugin
import xbmcvfs

from . import cache, listing, nav, player, rows, services, tmdb, trakt
from .common import HTTPError, home_get, home_set, is_android, log, notify, setting, url

INFO_WINDOW = 1100
SEARCH_WINDOW = 1101
SURPRISE_WINDOW = 1102
CONTENT = {"movie": "movies", "tv": "tvshows", "mixed": "videos", "all": "videos"}


def _directory(handle, items, content="videos"):
    xbmcplugin.setContent(handle, content)
    xbmcplugin.addDirectoryItems(handle, items, len(items))
    xbmcplugin.endOfDirectory(handle, succeeded=True, cacheToDisc=False)


def _fail(handle):
    if handle >= 0:
        xbmcplugin.endOfDirectory(handle, succeeded=False, cacheToDisc=False)


# ---------------------------------------------------------------- directory actions

def a_list(h, p):
    src = listing.SOURCES.get(p.get("src"))
    if not src:
        return _fail(h)
    if (p["src"].startswith("trakt") and not trakt.authed()) or \
            (not p["src"].startswith(("trakt", "signin", "jf_")) and not tmdb.configured()):
        if p.get("slot"):
            home_set(f"row.{p['slot']}.empty", "true")
        return _directory(h, [])
    items = src(p)
    if p.get("slot"):
        home_set(f"row.{p['slot']}.empty", "" if items else "true")
    _directory(h, items, CONTENT.get(p.get("media"), "videos"))


def a_details(h, p):
    if not p.get("id"):
        return _directory(h, [])
    items = listing.details_item(p["type"], p["id"])
    counts = listing.info_counts(p["type"], p["id"])
    home_set("info.watch_note", counts.pop("watch_note", ""))
    for k, v in counts.items():
        home_set(f"info.n_{k}", v or "")
    # the page shows the details list only once it holds this title (it keeps the last one meanwhile)
    if home_get("info.key") == f"{p['type']}:{p['id']}":
        home_set("info.ready", "1")
        # the rows below start only now: started together with the header they all compete
        # for the box's CPU and the header comes last (each call is a new Python process)
        for row in ("providers", "cast", "similar"):
            home_set(f"info.{row}_url", url(action=row, type=p["type"], id=p["id"]))
    _directory(h, items, CONTENT[p["type"]])


def a_providers(h, p):
    _directory(h, listing.provider_items(p["type"], p["id"]) if p.get("id") else [])


def a_apps(h, p):
    _directory(h, listing.app_items())


def a_cast(h, p):
    _directory(h, listing.cast_items(p["type"], p["id"]) if p.get("id") else [])


def a_similar(h, p):
    _directory(h, listing.similar_items(p["type"], p["id"]) if p.get("id") else [], CONTENT.get(p.get("type"), "videos"))


def a_seasons(h, p):
    ok = p.get("id") and p.get("type", "tv") == "tv"
    _directory(h, listing.season_items(p["id"]) if ok else [], "seasons")


def a_search_results(h, p):
    q, person = p.get("query", "").strip(), p.get("person", "").strip()
    if person:
        items = listing.add_titles(tmdb.person_credits(person, p["type"]), p["type"])
    else:
        items = listing.add_titles(tmdb.search(p["type"], q), p["type"]) if q else []
    home_set(f"search.n_{p['type']}", len(items) or "")
    _directory(h, items, CONTENT[p["type"]])


DIRECTORY = {
    "list": a_list, "details": a_details, "providers": a_providers, "apps": a_apps, "cast": a_cast,
    "similar": a_similar, "seasons": a_seasons, "search_results": a_search_results,
}


# ---------------------------------------------------------------- one-shot actions (RunPlugin / item clicks)

def r_tab(p):
    """Every tab uses the same rows on screen. Kodi keeps the old cards (and the place in them)
    until the new ones arrive, so hide them meanwhile and start each row at its first card."""
    slots = range(1, rows.SLOTS + 1)
    lists = [base + n for n in slots for base in (5000, 5200)]
    mine = _swapping()
    nav.rewind(5000, *lists)
    rows.publish(p.get("name", "home"))
    xbmc.executebuiltin("SetFocus(4000)")
    first = 5000 if home_get("tab") == "home" and not xbmc.getCondVisibility("Skin.HasSetting(hide_apps_row)") \
        else 5201 if home_get("row.1.style") == "landscape" else 5001
    for _ in range(20):
        if xbmc.getCondVisibility(f"Control.IsVisible({first})"):
            xbmc.executebuiltin(f"SetFocus({first})")
            break
        xbmc.sleep(50)
    _swapped(mine, lists)


def _swapping():
    mine = f"{time.time():.3f}"
    home_set("swapping", mine)
    return mine


def _swapped(mine, lists):
    """Show the rows again once the new cards are in (or after 10 s, whatever happened)."""
    loading = " | ".join(f"Container({c}).IsUpdating" for c in lists)
    end = time.time() + 10
    xbmc.sleep(300)  # let the lists notice their new content first
    while time.time() < end and home_get("swapping") == mine and xbmc.getCondVisibility(loading):
        xbmc.sleep(100)
    if home_get("swapping") == mine:
        nav.rewind(*lists)  # Kodi follows a card that is in both the old and the new row
        home_set("swapping", "")


def r_open(p):
    nav.leave(nav.INFO)
    _preview_from_focus()
    _show_title(p["type"], p["id"])


def r_back(p):
    page = nav.pop()
    if not page:
        return xbmc.executebuiltin("Action(Back)")
    if page["w"] == nav.SEARCH:
        home_set("search.query", page["query"])
        home_set("search.person", page["person"])
        xbmc.executebuiltin(f"ActivateWindow({SEARCH_WINDOW})", True)
        return nav.refocus(page, "9000")
    for k in nav.PRE:
        home_set(f"info.pre_{k}", page["pre"].get(k, ""))
    _show_title(page["type"], page["id"])
    nav.refocus(page, "9001")


def _show_title(media, tmdb_id):
    p = {"type": media, "id": tmdb_id}
    # Same title again: Kodi keeps the details as they are and won't ask for them again, so
    # everything known about it stays (clearing the counts left the page without any rows).
    new = home_get("info.key") != f"{p['type']}:{p['id']}"
    if new:
        home_set("info.ready", "")
        # forget the previous title's row counts first, or its cast and "more like this" rows show
        # (with the old title's people and posters) until the new page's details arrive
        for k in ("providers", "cast", "similar", "seasons"):
            home_set(f"info.n_{k}", "")
        home_set("info.watch_note", "")
        for row in ("providers", "cast", "similar"):
            home_set(f"info.{row}_url", "")
    home_set("info.type", p["type"])
    home_set("info.id", p["id"])
    home_set("info.key", f"{p['type']}:{p['id']}")
    # rows a movie never has: no content path, so Kodi doesn't start a plugin call for them
    home_set("info.seasons_url", url(action="seasons", type="tv", id=p["id"]) if p["type"] == "tv" else "")
    if not xbmc.getCondVisibility(f"Window.IsActive({INFO_WINDOW})"):
        xbmc.executebuiltin(f"ActivateWindow({INFO_WINDOW})", True)
    else:
        xbmc.executebuiltin("SetFocus(9000)")
    if new:  # start every row at its first card, not where the last title's row was left
        nav.rewind(1101, 1102, 1104, 1105)


def _preview_from_focus():
    """Show what we already know about the clicked item (it is still the focused one) while
    the full details load, so the page never sits empty or shows the previous title."""
    g = xbmc.getInfoLabel
    fanart = g("ListItem.Art(fanart)") or g("ListItem.Art(landscape)")
    meta = "  •  ".join(x for x in (g("ListItem.Year"), g("ListItem.Genre")) if x)
    for k, v in (("title", g("ListItem.Title") or g("ListItem.Label")), ("clearlogo", g("ListItem.Art(clearlogo)")),
                 ("fanart", fanart), ("meta", meta), ("plot", g("ListItem.Plot"))):
        home_set(f"info.pre_{k}", v)


def r_seasons(p):
    """The show page's Episodes button, or one of its seasons."""
    from . import seasonrail
    seasonrail.catalogue(p["id"], xbmc.getInfoLabel("Container(100).ListItem.Title"), p.get("season"))


def _title_uri(svc, media, tmdb_id):
    """Deep link into the app for this title, when the service has one (else the app's home)."""
    if not (svc.get("deeplink") and media in ("movie", "tv") and tmdb_id):
        return None
    try:
        d = tmdb.details(media, tmdb_id)
    except HTTPError:
        return None
    title = d.get("title") or d.get("name") or ""
    year = (d.get("release_date") or d.get("first_air_date") or "")[:4]
    return services.title_uri(svc, media, title, year)


def r_launch(p):
    svc = services.by_key(p.get("svc", ""))
    if not svc:
        return
    uri = _title_uri(svc, p.get("type"), p.get("id"))
    if p.get("signup"):
        services.suggest_signup(svc, uri)
    else:
        services.launch(svc, uri)


def r_episode(p, before_play=None):
    """Episode clicked: offer the user's services that carry the show, plus Trakt actions.
    Returns what was chosen. before_play runs first when a Kodi player is about to open."""
    try:
        d = tmdb.details("tv", p["id"])
    except HTTPError as e:
        return notify(f"TMDb error: {e}")
    have, other, note = listing.watch_options("tv", d)
    opts = [(f"{'Try' if s.get('_try') else 'Open'} {s['name']}", ("launch", s)) for s in have]
    opts += [(f"Sign up for {s['name']}", ("signup", s)) for s in other]
    if player.chosen():
        opts.insert(0, (f"Play with {setting('player_name') or 'your player'}", ("play", None)))
    if trakt.authed():
        opts.append(("Mark episode watched on Trakt", ("watched", None)))
    if not opts:
        return notify(note or "Not streaming in your region yet")
    i = xbmcgui.Dialog().contextmenu([o[0] for o in opts])
    if i < 0:
        return
    kind, s = opts[i][1]
    if kind == "play":
        if before_play:
            before_play()
        player.play("tv", p["id"], p["season"], p["episode"])
    elif kind == "launch":
        services.launch(s, _title_uri(s, "tv", p["id"]))
    elif kind == "signup":
        services.suggest_signup(s, _title_uri(s, "tv", p["id"]))
    else:
        trakt.api("POST", "/sync/history", body={"shows": [{"ids": {"tmdb": int(p["id"])}, "seasons": [
            {"number": int(p["season"]), "episodes": [{"number": int(p["episode"])}]}]}]})
        cache.delete_prefix("trakt:progress")
        notify("Marked watched")
    return kind


def r_person(p):
    nav.leave(nav.SEARCH)
    _show_results(p.get("name", ""), p.get("person", ""))


def _show_results(query, person=""):
    mine = _swapping()
    home_set("search.query", query)
    home_set("search.person", person)
    if not xbmc.getCondVisibility(f"Window.IsActive({SEARCH_WINDOW})"):
        xbmc.executebuiltin(f"ActivateWindow({SEARCH_WINDOW})", True)
    nav.rewind(1201, 1202)
    xbmc.executebuiltin("SetFocus(1201)")
    _swapped(mine, (1201, 1202))


def r_search(p):
    q = xbmcgui.Dialog().input("Search movies and shows")  # start empty: a new search, not an edit
    if not q:
        return
    if not nav.active(nav.SEARCH):
        nav.clear()
    _show_results(q)


def r_surprise(p):
    """New seed each press; the window's rows reload when it changes."""
    mine = _swapping()
    home_set("surprise.seed", str(int(time.time() * 1000) % 1000000000))
    if not xbmc.getCondVisibility(f"Window.IsActive({SURPRISE_WINDOW})"):
        xbmc.executebuiltin(f"ActivateWindow({SURPRISE_WINDOW})", True)
    nav.rewind(1211, 1212, 1213)
    xbmc.executebuiltin("SetFocus(1211)")
    _swapped(mine, (1211, 1212, 1213))


def _bump_info():
    home_set("info.rev", str(int(time.time())))


def r_watchlist_toggle(p):
    media, tid = p["type"], int(p["id"])
    try:
        if tid in trakt.watchlist_ids()[media]:
            trakt.watchlist_remove(media, tid)
            notify("Removed from My List")
        else:
            trakt.watchlist_add(media, tid)
            notify("Added to My List")
    except HTTPError as e:
        notify(f"Trakt error: {e}")
    _bump_info()


def r_mark_watched(p):
    try:
        trakt.mark_watched(p["type"], p["id"])
        notify("Marked watched")
    except HTTPError as e:
        notify(f"Trakt error: {e}")


def r_trailer_mute(p):
    from . import preview
    notify("Trailers muted" if preview.toggle_mute() else "Trailer sound on", ms=2000)


HOME_APP = "stream.uraeus.home"  # box home-screen app; also plays trailers (uraeus-home/TrailerActivity)


def _play_via_home_app(link):
    """Uraeus Home opens YouTube's own player, which closes when the trailer ends and doesn't
    autoplay the next video (Kodi can only pass text settings to apps; those need true/false).
    Kodi can't list Uraeus Home (it has no app tile), so try it and check Kodi's log for a failure."""
    token = f"trailer-{time.time():.3f}"
    log(f"{token}: opening via {HOME_APP}")
    xbmc.executebuiltin(f'StartAndroidActivity("{HOME_APP}","{HOME_APP}.TRAILER","","{link}",'
                        f'"268435456")', True)  # FLAG_ACTIVITY_NEW_TASK
    try:
        with open(xbmcvfs.translatePath("special://logpath/kodi.log"), "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 16384))
            tail = f.read().decode("utf-8", "replace")
        after = tail[tail.rfind(token):] if token in tail else ""
        if f"ExceptionOccurred launching {HOME_APP}" in after:
            log(f"{HOME_APP} isn't installed; opening the YouTube app directly")
            return False
    except OSError:
        pass
    return True


def r_trailer(p):
    try:
        keys = tmdb.trailer_keys(tmdb.details(p["type"], p["id"]))
    except HTTPError:
        keys = []
    try:
        keys += [k for k in tmdb.all_trailer_keys(p["type"], p["id"]) if k not in keys]
    except HTTPError:
        pass
    if not keys:
        return notify("No trailer found")
    if is_android():
        # The YouTube app plays it: no Google API key needed (the Kodi add-on wants one per
        # customer). Kodi stays where it is underneath, so when the trailer ends or Back is pressed
        # the customer is on this same title page with the same button focused.
        from . import services
        yt = services.by_key("youtube")
        if yt:
            link = f"https://www.youtube.com/watch?v={keys[0]}"
            installed = services.installed_packages()
            if installed is not None and services.installed_package(yt, installed) and _play_via_home_app(link):
                return
            return services.launch(yt, link, own_task=True,
                                   need="Trailers play in the YouTube app. Get it from the Play Store?")
    if not xbmc.getCondVisibility("System.HasAddon(plugin.video.youtube)"):
        return notify("Trailers need the YouTube app")
    from . import preview
    # Some trailers won't play here (blocked in this country, removed, private): YouTube says so
    # and nothing starts. Then try the title's next video (any language), up to 5 of them.
    player, monitor = xbmc.Player(), xbmc.Monitor()
    for key in keys[:5]:
        preview.start_trailer(f"plugin://plugin.video.youtube/play/?video_id={key}", windowed=False)
        started = time.time()
        while not monitor.abortRequested() and time.time() - started < 25:
            if monitor.waitForAbort(0.5):
                return
            if player.isPlayingVideo():
                return
            busy = xbmc.getCondVisibility("Window.IsVisible(busydialog) | Window.IsVisible(busydialognocancel)")
            if time.time() - started > 5 and not busy:
                break  # YouTube gave up on this one
        log(f"trailer {key} did not start, trying the next one")
    preview.release_mute()
    notify("This trailer isn't available here")


def r_trakt_auth(p):
    if not trakt.has_app():
        # customer-facing: no file paths. Installers add keys via uraeus-provision.json ("trakt").
        return xbmcgui.Dialog().ok("Trakt", "Trakt sign-in isn't available in this version of Uraeus yet.")
    try:
        dc = trakt.device_code()
    except HTTPError as e:
        return notify(f"Trakt error: {e}")
    from . import linkdialog
    url = dc.get("verification_url") or "https://auth.trakt.tv/activate"
    total = int(dc.get("expires_in", 600))
    interval, expires = int(dc.get("interval", 5)), time.time() + total
    if linkdialog.available():
        dlg = linkdialog.build("Sign in to Trakt", "On your phone or computer, go to", url,
                               code=dc["user_code"], buttons=["Cancel"])
        dlg.show()
        cancelled = lambda: dlg.closed  # noqa: E731
        update = lambda pct: dlg.set_progress(pct)  # noqa: E731
    else:
        dlg = xbmcgui.DialogProgress()
        dlg.create("Sign in to Trakt", f"On your phone or computer, go to [B]{linkdialog.short_url(url)}[/B][CR]"
                                       f"and enter this code:[CR][CR][B]{dc['user_code']}[/B]")
        cancelled = dlg.iscanceled
        update = lambda pct: dlg.update(int(pct))  # noqa: E731
    monitor = xbmc.Monitor()
    try:
        while time.time() < expires and not cancelled():
            update(100 * (expires - time.time()) / max(1, total))
            # wait in small steps so Cancel/Back feels instant
            for _ in range(interval * 4):
                if cancelled() or monitor.waitForAbort(0.25):
                    return
            try:
                res = trakt.poll_token(dc)
            except HTTPError as e:
                notify({404: "Invalid code", 409: "Code already used", 410: "Code expired",
                        418: "Sign-in denied"}.get(e.status, f"Trakt error {e.status}"))
                return
            if res == "slow":
                interval += 1
            elif isinstance(res, dict):
                notify(f"Signed in as {trakt.tokens().get('username') or 'Trakt user'}")
                rows.publish(bump=True)
                return
        if not cancelled():
            notify("Code expired. Try again.")
    finally:
        dlg.close()


def r_trakt_revoke(p):
    if xbmcgui.Dialog().yesno("Trakt", "Sign out of Trakt on this box?"):
        trakt.revoke()
        rows.publish(bump=True)
        notify("Signed out of Trakt")


def r_check_apps(p):
    pkgs = services.installed_packages()
    if pkgs is None:
        return xbmcgui.Dialog().ok("Installed apps", "App checks only work on the Android box.")
    lines = []
    for s_ in services.enabled():
        got = services.installed_package(s_, pkgs)
        mark = "[COLOR FF66DD88]Installed[/COLOR]" if got else "[COLOR FFFF6666]Not installed[/COLOR]"
        lines.append(f"{s_['name']}  -  {mark}  [COLOR 88FFFFFF]{got or ' / '.join(services.packages(s_))}[/COLOR]")
    xbmcgui.Dialog().textviewer("Your services on this box", "[CR]".join(lines) or "No services enabled.")


def r_clear_cache(p):
    cache.clear()
    rows.publish(bump=True)
    notify("Cache cleared")


def r_noop(p):
    pass


# ---------------------------------------------------------------- Jellyfin (the customer's own library)

def r_jellyfin_connect(p):
    from . import jellyfin, linkdialog
    dlg = xbmcgui.Dialog()
    busy = xbmcgui.DialogProgress()
    busy.create("Connect your Jellyfin server", "Looking for Jellyfin on your network...")
    found = jellyfin.discover()
    busy.close()
    labels = [f"{f.get('Name') or 'Jellyfin'}  ({f['Address']})" for f in found] + ["Type the server address"]
    pick = dlg.select("Which Jellyfin server?", labels) if found else len(found)
    if pick < 0:
        return
    if pick < len(found):
        server, name = found[pick]["Address"], found[pick].get("Name", "")
    else:
        typed = dlg.input("Jellyfin server address (for example 192.168.1.20:8096)")
        if not typed:
            return
        server, name = jellyfin.normalise(typed), ""
    try:
        info = jellyfin.server_info(server)
        name = name or info.get("ServerName", "")
    except HTTPError:
        return dlg.ok("Jellyfin", f"Couldn't reach a Jellyfin server at [B]{server}[/B].[CR]"
                                  "Check the address and that the box is on the same network.")
    if not jellyfin.quick_connect_enabled(server):
        return dlg.ok("Jellyfin", "Quick Connect is turned off on this server.[CR]"
                                  "Turn it on in Jellyfin: Dashboard > General > Quick Connect, then try again.")
    try:
        qc = jellyfin.quick_connect_start(server)
    except HTTPError as e:
        return notify(jellyfin.problem(e))
    page = server.rstrip("/") + "/web/#/quickconnect"
    body = "On your phone, open the Jellyfin app (Settings > Quick Connect), or go to"
    total, expires = 600, time.time() + 600
    if linkdialog.available():
        d = linkdialog.build("Sign in to Jellyfin", body, page, code=qc["Code"], buttons=["Cancel"])
        d.show()
        cancelled = lambda: d.closed  # noqa: E731
        update = lambda pct: d.set_progress(pct)  # noqa: E731
    else:
        d = xbmcgui.DialogProgress()
        d.create("Sign in to Jellyfin", f"{body} [B]{linkdialog.short_url(page)}[/B][CR]and enter [B]{qc['Code']}[/B]")
        cancelled = d.iscanceled
        update = lambda pct: d.update(int(pct))  # noqa: E731
    monitor = xbmc.Monitor()
    try:
        while time.time() < expires and not cancelled():
            update(100 * (expires - time.time()) / total)
            for _ in range(12):  # poll every 3 s, react to Cancel quickly
                if cancelled() or monitor.waitForAbort(0.25):
                    return
            try:
                ok = jellyfin.quick_connect_poll(server, qc["Secret"])
            except HTTPError as e:
                return notify("That code expired. Try again." if e.status in (400, 404) else f"Jellyfin error: {e}")
            if ok:
                s = jellyfin.quick_connect_finish(server, qc["Secret"], name)
                notify(f"Connected to {name or 'Jellyfin'} as {s.get('user') or 'you'}")
                rows.publish(bump=True)
                return
        if not cancelled():
            notify("That code expired. Try again.")
    finally:
        d.close()


def r_jellyfin_signout(p):
    from . import jellyfin
    if xbmcgui.Dialog().yesno("Jellyfin", "Disconnect this box from your Jellyfin server?"):
        jellyfin.sign_out()
        rows.publish(bump=True)
        notify("Jellyfin disconnected")


def r_jellyfin_rescan(p):
    from . import jellyfin
    if not jellyfin.connected():
        return notify("Connect a Jellyfin server first")
    jellyfin.try_again()
    try:
        jellyfin.rescan()
        notify("Jellyfin is scanning your library")
    except HTTPError as e:
        notify("Only a Jellyfin admin can start a scan" if e.status == 403 else jellyfin.problem(e))


def r_jellyfin_retry(p):
    """The card the Library tab shows while the server is away."""
    from . import jellyfin
    jellyfin.try_again()
    if not jellyfin.answers(jellyfin.state().get("server", "")):
        return notify(jellyfin.AWAY)
    rows.publish(bump=True)


def _jellyfin_li(it, start=0):
    from . import jellyfin
    title = it.get("Name", "")
    li = xbmcgui.ListItem(label=title, path=jellyfin.stream_url(it["Id"]), offscreen=True)
    tag = li.getVideoInfoTag()
    tag.setTitle(title)
    ids = {k.lower(): str(v) for k, v in (it.get("ProviderIds") or {}).items() if v}
    if ids:
        tag.setUniqueIDs(ids, "tmdb" if "tmdb" in ids else next(iter(ids)))
    if it.get("Type") == "Episode":
        tag.setMediaType("episode")
        tag.setTvShowTitle(it.get("SeriesName", ""))
        tag.setSeason(int(it.get("ParentIndexNumber") or 0))
        tag.setEpisode(int(it.get("IndexNumber") or 0))
    else:
        tag.setMediaType("movie")
    tag.setPlot(it.get("Overview") or "")
    li.setArt({"thumb": jellyfin.image_url(it["Id"]), "fanart": jellyfin.image_url(it["Id"], "Backdrop")})
    if start:
        li.setProperty("StartOffset", str(start))
    return li


def _jellyfin_queue(it, start):
    """(playlist, position). An episode queues its whole show, so the next one starts by itself
    and next/previous work. Extras (season 0) and movies play alone."""
    from . import jellyfin
    eps = [it]
    if it.get("Type") == "Episode" and it.get("SeriesId") and int(it.get("ParentIndexNumber") or 0) > 0:
        try:
            show = [e for e in jellyfin.episodes(it["SeriesId"])
                    if int(e.get("ParentIndexNumber") or 0) > 0 and e.get("LocationType") != "Virtual"]
            if any(e["Id"] == it["Id"] for e in show):
                eps = show
        except HTTPError as e:  # still play the one that was asked for
            log(f"jellyfin episode queue failed: {e}")
    pl = xbmc.PlayList(xbmc.PLAYLIST_VIDEO)
    pl.clear()
    pos = 0
    for i, e in enumerate(eps):
        here = e["Id"] == it["Id"]
        if here:
            pos = i
        pl.add(jellyfin.stream_url(e["Id"]), _jellyfin_li(it if here else e, start if here else 0))
    return pl, pos


def _stop_and_wait():
    """Let the current video close fully: opening another on top of it can leave the box's
    hardware decoder busy, which gives sound with no picture."""
    pl = xbmc.Player()
    if not pl.isPlaying():
        return
    from . import seasonrail
    seasonrail.moving(True)  # not the end of watching: another video follows
    pl.stop()
    mon = xbmc.Monitor()
    for _ in range(40):
        if not pl.isPlaying():
            break
        if mon.waitForAbort(0.1):
            return
    mon.waitForAbort(0.5)


def r_jellyfin_play(p):
    """Play a Jellyfin movie or episode; a show plays its next episode. Offers resume, except
    from Continue watching (resume=1), which goes straight to where it was left."""
    from . import jellyfin
    jellyfin.try_again()
    try:
        it = jellyfin.item(p["item"])
        if it.get("Type") == "Series":
            it = jellyfin.next_episode(it["Id"])
            if not it:
                return notify("No episodes on your server yet")
            it = jellyfin.item(it["Id"])
    except HTTPError as e:
        return notify(jellyfin.problem(e))
    ud = it.get("UserData") or {}
    start = (ud.get("PlaybackPositionTicks") or 0) / jellyfin.TICKS
    if start <= 60:
        start = 0
    elif not p.get("resume"):
        mins = int(start // 60)
        label = f"{mins // 60}:{mins % 60:02d}:{int(start % 60):02d}" if mins >= 60 else f"{mins}:{int(start % 60):02d}"
        r = xbmcgui.Dialog().contextmenu([f"Resume from {label}", "Play from the start"])
        if r < 0:
            return
        if r == 1:
            start = 0
    from . import preview
    preview.release_mute()  # a trailer may be playing (and muted): this is real content
    home_set("jellyfin.playing", it["Id"])  # someone pressed play (see service.undo_wake_replay)
    _stop_and_wait()
    pl, pos = _jellyfin_queue(it, start)
    xbmc.Player().play(pl, startpos=pos)


def r_jellyfin_show(p):
    """A show in the Library tab, or the player's Episodes tile (playing = what is on)."""
    from . import seasonrail
    seasonrail.library(p["item"], p.get("playing") or "")


def r_player_choose(p):
    player.choose()


def r_play(p):
    player.play(p.get("type", "movie"), p["id"], p.get("season"), p.get("episode"))


RUN = {
    "player_choose": r_player_choose, "play": r_play,
    "tab": r_tab, "open": r_open, "back": r_back, "rail": r_seasons, "launch": r_launch, "episode": r_episode,
    "person": r_person, "search": r_search, "jellyfin_connect": r_jellyfin_connect, "jellyfin_signout": r_jellyfin_signout, "jellyfin_play": r_jellyfin_play, "jellyfin_show": r_jellyfin_show, "jellyfin_rescan": r_jellyfin_rescan, "jellyfin_retry": r_jellyfin_retry, "trailer_mute": r_trailer_mute, "surprise": r_surprise, "watchlist_toggle": r_watchlist_toggle, "mark_watched": r_mark_watched,
    "trailer": r_trailer, "trakt_auth": r_trakt_auth, "trakt_revoke": r_trakt_revoke, "check_apps": r_check_apps,
    "clear_cache": r_clear_cache, "noop": r_noop,
}


def run(argv=None, t_import=None):
    t0 = time.time()
    argv = argv or sys.argv
    try:
        _run(argv)
    finally:
        took = time.time() - t0
        q = argv[2] if len(argv) > 2 else ""
        if took + (t_import or 0) > 1.5:  # slow page loads are worth a line in the log
            log(f"slow: {q[:60]} run={took*1000:.0f}ms import={(t_import or 0)*1000:.0f}ms")


def _run(argv):
    handle = int(argv[1]) if len(argv) > 1 and argv[1].lstrip("-").isdigit() else -1
    query = argv[2][1:] if len(argv) > 2 and argv[2].startswith("?") else ""
    p = dict(urllib.parse.parse_qsl(query))
    action = p.get("action", "")
    try:
        if action in DIRECTORY:
            return DIRECTORY[action](handle, p)
        if action in RUN:
            RUN[action](p)
            if handle >= 0:  # item click on a non-playable item: close the request cleanly
                xbmcplugin.endOfDirectory(handle, succeeded=False, cacheToDisc=False)
            return
        # Opened from the Add-ons menu: show the Movies/TV home rows as folders
        _root(handle)
    except HTTPError as e:
        log(f"{action}: {e} {getattr(e, 'body', '')[:200]}")
        _hide_row(action, p)
        if action in DIRECTORY and e.status == 404:
            pass  # a row with nothing behind it: just leave it empty
        elif e.status == 401 and not tmdb.configured():
            notify("Add your TMDb key in Uraeus settings")
        else:
            notify(f"Network error ({e.status or 'offline'})")
        _fail(handle)
    except Exception:  # never let one broken row take down the screen
        import traceback
        log(f"{action} failed:\n{traceback.format_exc()}", xbmc.LOGERROR)
        if action in RUN:
            notify("Something went wrong (details in the Kodi log)")
        _hide_row(action, p)
        _fail(handle)


def _hide_row(action, p):
    """A home row whose source failed (Trakt down, offline) hides instead of sitting empty."""
    if action == "list" and p.get("slot"):
        home_set(f"row.{p['slot']}.empty", "true")


def _root(handle):
    items = []
    for tab in ("home", "movies", "tv"):
        for r in rows.rows_for(tab):
            li = xbmcgui.ListItem(label=f"{tab.title()} · {r['label']}", offscreen=True)
            items.append((listing.url(action="list", **r["params"]), li, True))
    _directory(handle, items)
