"""The Season rail: one screen to choose a season and an episode.

Seasons on the left, that season's episodes on the right; the highlighted episode opens up. The
layout is the skin's Uraeus_Seasons.xml, what it shows comes from seasons.py.

It is a dialog, so the page it was opened from stays exactly as it was underneath. A dialog would
also cover a video, so it closes while one plays and opens again on the episode last watched.
"""
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import xbmc
import xbmcgui

from . import seasons
from .common import ADDON, HTTPError, home_get, home_set, log, notify
from .listing import clean_text

XML = "Uraeus_Seasons.xml"
RAIL, LIST = 60, 50
PLOT_W, PLOT_SIZE = 855, 27   # the description's width and font size in the 1080p layout
BACK = (xbmcgui.ACTION_NAV_BACK, xbmcgui.ACTION_PREVIOUS_MENU)
MOVING = "player.moving"      # set while Uraeus itself swaps one video for another


# ---------------------------------------------------------------- where the episodes come from

class Library:
    """A show on the customer's Jellyfin server: every episode in one call."""

    def __init__(self, series, playing=""):
        self.series, self.playing = series, playing
        self.title, self.seasons = "", []

    def load(self):
        from . import jellyfin
        jellyfin.try_again()

        def still(it):
            return jellyfin.image_url(it["Id"], "Primary", 960) if (it.get("ImageTags") or {}).get("Primary") else ""
        items = jellyfin.episodes(self.series)
        self.title = items[0].get("SeriesName") or "Episodes" if items else ""
        self.seasons = seasons.from_jellyfin(items, still, jellyfin.TICKS)

    def fetch(self, season):
        pass

    def start(self):
        return self.find(self.playing) or seasons.where_to_start(self.seasons)

    def find(self, item):
        return next(((i, j) for i, s in enumerate(self.seasons) for j, e in enumerate(s.eps)
                     if item and e.item == item), None)


class Catalogue:
    """A show from TMDb, watched marks from Trakt. Seasons load one by one: they are large."""

    def __init__(self, tmdb_id, title="", season=None):
        self.id, self.title, self.opened_on = tmdb_id, title, season
        self.seasons, self.seen, self.going, self.details = [], set(), {}, {}

    def load(self):
        from . import tmdb
        marks = threading.Thread(target=self._marks, daemon=True)
        marks.start()
        self.details = tmdb.details("tv", self.id)
        self.title = self.details.get("name") or self.title
        marks.join(6)  # Trakt slow or down: the episodes show without marks
        self.seasons = seasons.from_details(self.details, self.seen)

    def _marks(self):
        from . import tmdb, trakt
        if not trakt.authed():
            return
        try:
            imdb = (tmdb.details("tv", self.id).get("external_ids") or {}).get("imdb_id")
            if imdb:
                self.seen, self.going = seasons.trakt_marks(
                    trakt.show_progress(imdb), trakt.playback("episodes"), self.id)
        except HTTPError as e:
            log(f"season rail: no Trakt marks: {e}")

    def fetch(self, season):
        if season.eps is None:
            from . import tmdb
            data = tmdb.season(self.id, season.number)
            season.eps = seasons.tmdb_episodes(data, self.details, lambda e: tmdb.art(e.get("still_path"), "still"),
                                               self.seen, self.going)

    def start(self):
        i = next((i for i, s in enumerate(self.seasons) if str(s.number) == str(self.opened_on)), None)
        if i is None:
            i = seasons.first_season(self.seasons, self.details, self.seen, self.going)
        self.fetch(self.seasons[i])
        return i, seasons.next_index(self.seasons[i].eps)


# ---------------------------------------------------------------- the screen

def _row(e, i, n):
    li = xbmcgui.ListItem(label=clean_text(e.title), offscreen=True)
    plot = seasons.wrap(clean_text(e.plot), PLOT_W, PLOT_SIZE)
    li.setProperties({"number": str(e.number), "side": e.side, "action": e.action, "lines": str(len(plot)),
                      "watched": "true" if e.watched else "", "soon": "true" if e.unreleased else "",
                      "shift": str(seasons.shift(i, n)), **{f"plot{k + 1}": t for k, t in enumerate(plot)}})
    li.setArt({"thumb": e.still})
    if e.percent:
        li.getVideoInfoTag().setResumePoint(e.at, e.total)
    return li


class Rail(xbmcgui.WindowXMLDialog):
    def __init__(self, *args, **kwargs):
        super().__init__(*args)
        self.show_, self.place, self.choose = kwargs["show"], kwargs["place"], kwargs["choose"]
        self.lock = threading.RLock()
        self.shown = None      # index of the season the list holds
        self.picked = None     # episode to play once this has closed
        self.gone = self.began = False

    def onInit(self):
        if self.began:
            return
        self.began = True
        self.setProperty("title", self.show_.title)
        # on its own thread, so Back works while a slow server is being asked
        threading.Thread(target=self._begin, daemon=True).start()

    def _begin(self):
        s = self.show_
        try:
            back = bool(s.seasons)  # returning from a video: show it at once, then ask for the new marks
            if not back:
                self.setProperty("busy", "true")
                s.load()
                if not s.seasons:
                    notify("No episodes found for this show yet")
                    return self.leave()
                self.place = self.place or s.start()
            if self.gone:
                return
            self.setProperty("title", s.title)
            self._fill_rail(self.place[0])
            self._fill(*self.place)
            self.setProperty("busy", "")
            self._focus(LIST)
            if back:
                xbmc.sleep(2500)  # the server gets the last position just after the video closes
                self._refresh()
            self._rest()
        except HTTPError as e:
            from . import jellyfin
            log(f"season rail: {e}")
            if not self.gone and self.shown is None:
                notify(jellyfin.problem(e) if isinstance(s, Library) else f"Network error ({e.status or 'offline'})")
                self.leave()
        except Exception as e:
            log(f"season rail failed: {type(e).__name__}: {e}", xbmc.LOGERROR)
            if self.shown is None:
                self.leave()

    def _refresh(self):
        """New watched marks under the same highlighted episode."""
        if self.gone or not isinstance(self.show_, Library):
            return
        fresh = Library(self.show_.series)
        fresh.load()
        with self.lock:
            if self.gone or self.shown is None or not fresh.seasons:
                return
            had = RAIL if self._focused() == RAIL else LIST
            season = self.show_.seasons[self.shown]
            at = max(0, self.getControl(LIST).getSelectedPosition())
            item = season.eps[min(at, len(season.eps) - 1)].item
            self.show_.seasons = fresh.seasons
            i, j = fresh.find(item) or fresh.start()
            self._fill_rail(i)
            self._fill(i, j)
        self._keep_focus(had)

    def _rest(self):
        """Load the other seasons, nearest first, so moving along the rail doesn't wait."""
        todo = sorted((s for s in self.show_.seasons if s.eps is None),
                      key=lambda s: abs(self.show_.seasons.index(s) - (self.shown or 0)))

        with ThreadPoolExecutor(3) as pool:
            list(pool.map(self._load_one, todo))

    def _load_one(self, season):
        if self.gone:
            return
        failed = False
        try:
            self.show_.fetch(season)
        except HTTPError as e:
            log(f"season rail: season {season.number}: {e}")
            failed = True
        i = self.show_.seasons.index(season)
        with self.lock:
            if self.gone or self.shown != i or not self.getProperty("busy"):
                return
            if failed:  # moving away and back tries again
                self.setProperty("busy", "")
                return notify("Can't load this season right now")
            self._fill(i)  # someone is already waiting on this one

    # ---- filling the two lists
    def _fill_rail(self, at):
        rows = []
        for s in self.show_.seasons:
            li = xbmcgui.ListItem(label=s.name, offscreen=True)
            li.setProperty("summary", s.summary)
            rows.append(li)
        c = self.getControl(RAIL)
        c.reset()
        c.addItems(rows)
        c.selectItem(at)

    def _fill(self, i, at=None):
        with self.lock:
            self.shown = i
            eps, c = self.show_.seasons[i].eps, self.getControl(LIST)
            c.reset()
            self.setProperty("busy", "true" if eps is None else "")
            if eps:
                c.addItems([_row(e, k, len(eps)) for k, e in enumerate(eps)])
                c.selectItem(seasons.next_index(eps) if at is None else min(at, len(eps) - 1))

    def _focus(self, control):
        for _ in range(20):  # a list can't take focus until Kodi has drawn its new rows
            if self.gone:
                return
            self.setFocusId(control)
            xbmc.sleep(30)
            if self._focused() == control:
                return

    def _focused(self):
        try:
            return self.getFocusId()
        except RuntimeError:  # nothing has focus
            return 0

    def _keep_focus(self, control):
        """Kodi can drop the focus of a list refilled under it, a frame or so later. The next key
        would only bring it back instead of doing its job."""
        for _ in range(10):
            xbmc.sleep(50)
            if self.gone:
                return
            if not self._focused():
                self._focus(control)

    # ---- the remote
    def onAction(self, action):
        if action.getId() in BACK:
            return self.leave()
        if self.shown is None or self.gone:
            return
        i = self.getControl(RAIL).getSelectedPosition()
        if 0 <= i < len(self.show_.seasons) and i != self.shown:
            self._fill(i)
            season = self.show_.seasons[i]
            if season.eps is None:
                threading.Thread(target=self._load_one, args=(season,), daemon=True).start()

    def onClick(self, control):
        if self.shown is None or self.gone:
            return
        if control == RAIL:
            return self.setFocusId(LIST)
        if control != LIST:
            return
        eps = self.show_.seasons[self.shown].eps or []
        j = self.getControl(LIST).getSelectedPosition()
        if not 0 <= j < len(eps) or eps[j].unreleased:
            return
        self.place = (self.shown, j)
        self.choose(self, eps[j])

    def leave(self, picked=None):
        self.picked, self.gone = picked, True
        self.close()


def _open(show, place, choose):
    d = Rail(XML, ADDON.getAddonInfo("path"), "Default", "1080i", show=show, place=place, choose=choose)
    d.doModal()
    d.gone = True
    place, picked = d.place, d.picked
    del d
    return place, picked


# ---------------------------------------------------------------- while a video plays

class Watch(xbmc.Player):
    """Follows playback started from the rail until the last video of it has ended."""

    def __init__(self):
        super().__init__()
        self.over = False
        self.file, self.at, self.total = "", 0.0, 0.0

    def onAVStarted(self):
        self.over = False

    def onPlayBackStopped(self):
        self.over = not _moving()

    def onPlayBackEnded(self):
        pl = xbmc.PlayList(xbmc.PLAYLIST_VIDEO)
        self.over = pl.getposition() >= pl.size() - 1  # else Kodi goes on to the next episode

    def onPlayBackError(self):
        self.over = True

    def wait(self, seconds=30):
        """False when nothing started, or the add-on is being stopped."""
        monitor, idle, started, end = xbmc.Monitor(), 0.0, False, time.time() + seconds
        while not monitor.waitForAbort(0.1):
            if self.isPlayingVideo():
                started, idle = True, 0.0
                try:
                    self.file, self.at = self.getPlayingFile(), self.getTime()
                    self.total = self.getTotalTime() or self.total
                except RuntimeError:
                    pass
            elif not started:
                if time.time() > end or self.over:
                    return False
            elif self.over:
                return True
            else:
                idle += 0.1
                if idle > (20 if _moving() else 4):  # no word from Kodi: it has ended all the same
                    return True
        return False


def _moving():
    try:
        return time.time() - float(home_get(MOVING) or 0) < 15
    except ValueError:
        return False


def moving(on):
    home_set(MOVING, f"{time.time():.1f}" if on else "")


class Spot:
    """The page the rail was opened from: Kodi puts its focus back at the start after a video."""

    def __init__(self):
        self.window = xbmcgui.getCurrentWindowId()
        self.control = xbmc.getInfoLabel("System.CurrentControlId")
        self.item = xbmc.getInfoLabel(f"Container({self.control}).CurrentItem")

    def restore(self):
        """False when the customer went somewhere else meanwhile."""
        for _ in range(20):
            if xbmcgui.getCurrentWindowId() == self.window:
                break
            xbmc.sleep(100)
        else:
            return False
        if self.control.isdigit():
            at = f",{int(self.item) - 1},absolute" if self.item.isdigit() else ""
            xbmc.executebuiltin(f"SetFocus({self.control}{at})", True)  # before the rail is on top of it
        return True


# ---------------------------------------------------------------- opening it

def library(series, playing=""):
    """A show in the Library tab, or (playing=item id) the player's Episodes tile."""
    from . import jellyfin, router
    show, place = Library(series, playing), None
    spot = Spot()
    while True:
        place, ep = _open(show, place, lambda d, e: d.leave(e))
        if not ep:
            return
        if ep.item == playing:
            return  # it is already on, underneath
        watch = Watch()
        slept = home_get("slept")
        router.r_jellyfin_play({"item": ep.item, "resume": "1"})
        if playing or not watch.wait():
            return  # from the player: the rail that started the show is still waiting underneath
        if home_get("slept") != slept or not spot.restore():
            return  # the box slept, or they went to another page: don't pop up there
        last = show.find(jellyfin.item_id_from_url(watch.file))
        if last:  # the next episodes may have followed: open on the one watched last
            place = last
            e = show.seasons[last[0]].eps[last[1]]
            e.at, near = watch.at, watch.total and watch.at > 0.9 * watch.total
            if near:  # as Jellyfin counts it; its own answer follows in a moment
                e.at, e.watched = 0, True


def catalogue(tmdb_id, title="", season=None):
    """A show's page (TMDb): OK on an episode offers the apps that have it, over the rail."""
    from . import router
    show, place = Catalogue(tmdb_id, title, season), None
    spot = Spot()

    def choose(dialog, e):
        p = {"id": tmdb_id, "season": e.season, "episode": e.number}
        kind = router.r_episode(p, before_play=lambda: dialog.leave(e))
        if kind == "watched":
            e.watched, e.at = True, 0
            with dialog.lock:
                dialog._fill_rail(dialog.shown)
                dialog._fill(*dialog.place)
    while True:
        watch = Watch()
        place, ep = _open(show, place, choose)
        if not ep or not watch.wait() or not spot.restore():
            return
