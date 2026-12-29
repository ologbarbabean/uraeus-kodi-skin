"""The player's own screens (v2):

  - Scrubbing: hold left/right to glide through the video, faster the longer it is held. The
    video keeps playing; a marker, a preview picture and the time show the target. OK jumps,
    and so does letting go for a moment. Back cancels.
  - Up next: a small card 15 seconds before the credits (or before the end when the server has
    no credits marker). OK plays the next episode now, Back stays with this one.

Kodi can't hold a seek back until OK is pressed, so left/right are mapped (keymap_xml) to a
notification; the service gets it and opens the dialog here. Each dialog lives on its own
thread: Kodi runs a window's callbacks on the thread that made it, and the service loop has to
stay free for progress reports.
"""
import os
import threading
import time

import xbmc
import xbmcgui
import xbmcvfs

from . import jellyfin
from .common import ADDON, home_set, log

SCRUB_XML, NEXT_XML = "Uraeus_Scrub.xml", "Uraeus_UpNext.xml"
UP_NEXT = 15        # seconds of countdown
SETTLE = 3.0        # let go this long after scrubbing and it jumps by itself
TAP = 10            # seconds for a single press
HOLD_GAP = 0.25     # presses closer together than this are one long press (remotes repeat ~20/s)
SPEED, SPEED_DOUBLES = 30.0, 1.0  # seconds of video per second held; doubles this often

BACK = (xbmcgui.ACTION_NAV_BACK, xbmcgui.ACTION_PREVIOUS_MENU)
OK = (xbmcgui.ACTION_SELECT_ITEM,)
LEFT, RIGHT = (xbmcgui.ACTION_MOVE_LEFT, 21, 78), (xbmcgui.ACTION_MOVE_RIGHT, 20, 77)
STOP, PLAY = (xbmcgui.ACTION_STOP,), (xbmcgui.ACTION_PLAYER_PLAYPAUSE, 12, 68, 79)

KEYMAP_PATH = "special://profile/keymaps/uraeus_player.xml"
_N = "NotifyAll(plugin.video.uraeus,%s)"
_MAP = {"left": _N % "left", "right": _N % "right", "down": "OSD", "up": "noop"}


def keymap_xml():
    def block(tag, keys):
        return f"<{tag}>" + "".join(f"<{k}>{a}</{k}>" for k, a in keys.items()) + f"</{tag}>"
    keyboard = dict(_MAP, enter="PlayPause", backspace="Stop", escape="Stop", browser_back="Stop",
                    fastforward=_N % "right", rewind=_N % "left")
    keyboard["return"] = "PlayPause"
    remote = dict(_MAP, select="PlayPause", back="Stop", forward=_N % "right", reverse=_N % "left")
    # Android sends the remote's Back as Backspace. While typing, Kodi then only erased a letter,
    # and with nothing typed Back did nothing at all: there was no way out but Done.
    typing = "".join(f"<{w}>" + block("keyboard", {"backspace": "Back"}) + f"</{w}>"
                     for w in ("VirtualKeyboard", "NumericInput"))
    return ("<!-- Written by plugin.video.uraeus (playerui.py): the player's remote keys -->\n"
            "<keymap><FullscreenVideo>" + block("keyboard", keyboard) + block("remote", remote)
            + "</FullscreenVideo>" + typing + "</keymap>\n")


def sync_keymap():
    """These keys only make sense with the Uraeus skin: take them away under any other."""
    path = xbmcvfs.translatePath(KEYMAP_PATH)
    try:
        with open(path, encoding="utf-8") as f:
            have = f.read()
    except OSError:
        have = ""
    want = keymap_xml() if xbmc.getSkinDir() == "skin.uraeus" else ""
    if have == want:
        return
    if want:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(want)
    else:
        os.remove(path)
    xbmc.executebuiltin("Action(reloadkeymaps)")
    log("player keys " + ("installed" if want else "removed"))


# ---------------------------------------------------------------- plain logic (unit tested)

def clock(seconds):
    s = max(0, int(seconds))
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def offset(seconds):
    return ("-" if seconds < 0 else "+") + clock(abs(round(seconds)))


class Glide:
    """Turns key presses into a target time."""

    def __init__(self, at, total):
        self.target, self.total = float(at), float(total)
        self.way, self.last, self.since = 0, 0.0, 0.0

    def press(self, way, now):
        gap = now - self.last
        if way == self.way and gap <= HOLD_GAP:
            top = max(120.0, self.total / 12)  # the whole video in about 12 s at full speed
            speed = min(top, SPEED * 2 ** ((now - self.since) / SPEED_DOUBLES))
            step = speed * gap
        else:
            self.since, step = now, TAP
        self.way, self.last = way, now
        self.target = min(max(0.0, self.target + way * step), max(0.0, self.total - 5))


def credits_start(chapters, segments, total):
    """Seconds where the credits begin, or 0 when the server doesn't know."""
    t = jellyfin.TICKS
    marks = [s.get("StartTicks", 0) / t for s in segments if s.get("Type") == "Outro"]
    if not marks:
        marks = [c.get("StartPositionTicks", 0) / t for c in chapters
                 if "credits" in (c.get("Name") or "").lower()]
    marks = [m for m in marks if m > total / 2]  # not the opening credits
    return min(marks) if marks else 0


class Sheets:
    """Jellyfin's preview pictures ("trickplay"): sheets of small stills, one every few seconds.
    Kept in special://temp because Kodi shows files there as they are; anywhere else it would
    shrink the whole sheet into its picture cache first."""

    def __init__(self, item_id, info):
        self.item_id, self.info, self.ready = item_id, info, set()

    def spot(self, seconds):
        """(sheet number, column, row) for a moment in the video."""
        i = self.info
        n = min(int(seconds * 1000 / i["Interval"]), i["ThumbnailCount"] - 1)
        sheet, n = divmod(max(0, n), i["TileWidth"] * i["TileHeight"])
        return sheet, n % i["TileWidth"], n // i["TileWidth"]

    def path(self, sheet):
        return f"special://temp/uraeus_scrub/{self.item_id}_{sheet}.jpg"

    def fetch(self):
        folder = xbmcvfs.translatePath("special://temp/uraeus_scrub/")
        os.makedirs(folder, exist_ok=True)
        for f in os.listdir(folder):
            if not f.startswith(self.item_id):  # only keep the video being watched
                os.remove(os.path.join(folder, f))
        per = self.info["TileWidth"] * self.info["TileHeight"]
        for n in range((self.info["ThumbnailCount"] + per - 1) // per):
            path = xbmcvfs.translatePath(self.path(n))
            if not os.path.exists(path):
                data = jellyfin.trickplay_sheet(self.item_id, self.info["Width"], n)
                with open(path + ".part", "wb") as f:
                    f.write(data)
                os.replace(path + ".part", path)
            self.ready.add(n)


# ---------------------------------------------------------------- dialogs

class _Dialog(xbmcgui.WindowXMLDialog):
    def onInit(self):
        self.up = True

    def finish(self):
        self.done = True


def repaint():
    """Kodi draws its screens on a layer over the video and skips frames while one plays, so the
    frame that clears a closed screen can get lost (seen after a jump: the timeline stayed up
    until the next key). The skin's full-screen video has a next to invisible sheet; showing and
    hiding it makes Kodi draw the layer again."""
    for _ in range(3):
        for on in ("true", ""):
            home_set("repaint", on)
            xbmc.sleep(250)


def _open(cls, xml, **state):
    d = cls(xml, ADDON.getAddonInfo("path"), "Default", "1080i")
    d.up = d.done = False
    for k, v in state.items():
        setattr(d, k, v)
    return d


class Scrub(_Dialog):
    BAR, PLAYED, NOW, HEAD, CARD, SHEET = 300, 301, 302, 303, 310, 312
    BAR_W, CARD_W, HEAD_W = 1752, 390, 42

    def onInit(self):
        bar = self.getControl(self.BAR)
        self.k = bar.getWidth() / self.BAR_W  # 2 in the 4K layout
        self.x, self.y = bar.getPosition()
        self.shown = None
        self.up = True

    def onAction(self, action):
        a, now = action.getId(), time.time()
        if a in LEFT or a in RIGHT:
            self.glide.press(-1 if a in LEFT else 1, now)
        elif a in OK:
            self.jump = True
            self.finish()
        elif a in BACK:
            self.finish()
        elif a in STOP:
            xbmc.executebuiltin("PlayerControl(Stop)")
            self.finish()
        elif a in PLAY:
            xbmc.executebuiltin("PlayerControl(Play)")

    def draw(self, at):
        g, k = self.glide, self.k
        key = (round(g.target, 1), int(at))
        if key == self.shown:
            return
        self.shown = key
        spot = int(self.BAR_W * k * g.target / g.total)
        self.getControl(self.PLAYED).setWidth(max(1, spot))
        self.getControl(self.HEAD).setPosition(int(self.x + spot - self.HEAD_W * k / 2),
                                               self.getControl(self.HEAD).getY())
        self.getControl(self.NOW).setPosition(int(self.x + self.BAR_W * k * at / g.total),
                                              self.getControl(self.NOW).getY())
        card = self.getControl(self.CARD)
        left = min(max(self.x, self.x + spot - self.CARD_W * k / 2),
                   self.x + (self.BAR_W - self.CARD_W) * k)
        card.setPosition(int(left), card.getY())
        self.setProperty("target", clock(g.target))
        self.setProperty("offset", offset(g.target - at))
        self.setProperty("now", clock(at))
        self.setProperty("left", "-" + clock(g.total - at))
        self.picture()

    def picture(self):
        s = self.sheets
        sheet, col, row = s.spot(self.glide.target) if s else (-1, 0, 0)
        if not s or sheet not in s.ready:
            self.setProperty("sheet", "")
            return
        pic = self.getControl(self.SHEET)
        w, h = int(384 * self.k), int(216 * self.k)
        pic.setWidth(w * s.info["TileWidth"])
        pic.setHeight(h * s.info["TileHeight"])
        pic.setPosition(-col * w, -row * h)
        self.setProperty("sheet", s.path(sheet))


class UpNext(_Dialog):
    def onAction(self, action):
        a = action.getId()
        if a in OK:
            self.answer = "play"
        elif a in BACK:
            self.answer = "stay"
        elif a in LEFT or a in RIGHT:
            self.answer = "left" if a in LEFT else "right"
        elif a in STOP:
            xbmc.executebuiltin("PlayerControl(Stop)")
        elif a in PLAY:
            xbmc.executebuiltin("PlayerControl(Play)")
            return
        else:
            return
        self.finish()


class Screens:
    """Owned by the service. `player` is the service's Player."""

    def __init__(self, player):
        self.player = player
        self.busy = False
        self.glide = None    # while scrubbing
        self.info = {}       # about the playing Jellyfin item: id, series, credits, sheets
        self.answered = ""   # file whose Up next card was already answered

    # ---- what the server knows about the video, read once when it starts
    def load(self, item_id):
        self.info = {"id": item_id}
        self.publish()
        if item_id:
            threading.Thread(target=self._load, args=(self.info,), daemon=True).start()

    def _load(self, info):
        try:
            it = jellyfin.item(info["id"])
            info["series"] = it.get("SeriesId") or ""
            info["credits"] = credits_start(it.get("Chapters") or [], jellyfin.segments(info["id"]),
                                            (it.get("RunTimeTicks") or 0) / jellyfin.TICKS)
            self.publish()
            pics = jellyfin.trickplay(it)
            if pics:
                sheets = Sheets(info["id"], pics)
                info["sheets"] = sheets
                sheets.fetch()
        except Exception as e:  # extras only: the video plays without them
            log(f"player extras failed: {e}")

    def publish(self):
        """What the tiles need: is there a show to list, is there an episode after this one."""
        home_set("player.series", "true" if self.info.get("series") else "")
        home_set("player.next", "true" if self.following() else "")

    @staticmethod
    def following():
        """The queue's next item, or None."""
        pl = xbmc.PlayList(xbmc.PLAYLIST_VIDEO)
        pos = pl.getposition()
        return pl[pos + 1] if 0 <= pos < pl.size() - 1 else None

    # ---- keys and tiles
    def command(self, name):
        if name in ("left", "right"):
            way = -1 if name == "left" else 1
            if self.glide:  # the key is held and the screen is still opening
                self.glide.press(way, time.time())
            elif self.busy:
                log(f"player key {name} dropped: another screen is up")
            else:
                self._start(self._scrub, way)
        elif name == "next":
            xbmc.executebuiltin("Dialog.Close(videoosd,true)")
            self.player.skip = {"finished": False}
        elif name == "episodes" and self.info.get("series"):
            xbmc.executebuiltin("Dialog.Close(videoosd,true)")
            self._start(self._episodes, self.info["series"])

    def _start(self, fn, *args):
        if self.busy:
            return
        self.busy = True
        threading.Thread(target=self._guard, args=(fn, args), daemon=True).start()

    def _guard(self, fn, args):
        try:
            fn(*args)
        except Exception as e:
            log(f"player screen error: {e}")
        finally:
            home_set("scrub", "")
            self.glide = None
            self.busy = False
        repaint()

    def _episodes(self, series):
        from . import router
        router.r_jellyfin_show({"item": series, "playing": self.info.get("id")})

    def _scrub(self, way):
        p = xbmc.Player()
        try:
            total, at = p.getTotalTime(), max(0.0, p.getTime())
            file = p.getPlayingFile()
        except RuntimeError:
            return
        if total < 30:  # live or still opening: nothing to scrub through
            return
        self.glide = glide = Glide(at, total)
        glide.press(way, time.time())
        home_set("scrub", "true")  # hides the pause bar underneath
        d = _open(Scrub, SCRUB_XML, glide=glide, sheets=self.info.get("sheets"), jump=False)
        d.show()
        log(f"scrub opened at {clock(at)}")
        try:
            while not d.done:
                xbmc.sleep(40)
                try:
                    if p.getPlayingFile() != file:  # the next episode started
                        return
                    at = max(0.0, p.getTime())
                except RuntimeError:  # ended or stopped
                    return
                if d.up:
                    d.draw(at)
                if time.time() - glide.last > SETTLE:
                    d.jump = True
                    break
        finally:
            d.close()
        log(f"scrub closed: {'jump to ' + clock(glide.target) if d.jump else 'cancelled'}")
        if d.jump:  # after closing: see repaint()
            p.seekTime(glide.target)

    # ---- Up next
    def tick(self):
        """Every service loop: is it time for the card? Has a stayed-with episode finished?"""
        p = self.player
        if not (p.jf_id and p.file and self.info.get("id") == p.jf_id):
            return
        try:
            at, total = p.getTime(), p.getTotalTime()
        except RuntimeError:
            return
        if total <= 0:
            return
        if self.answered == p.file:
            if p.stay and total - at < 0.8:
                p.stay = False
                p.finished()
                p.stop()
            return
        mark = self.info.get("credits") or total
        if self.busy or not 1 < mark - at <= UP_NEXT:
            return
        if not xbmc.getCondVisibility("Window.IsActive(fullscreenvideo) + !System.HasActiveModalDialog"):
            return
        following = self.following()
        if following:
            self._start(self._up_next, p.file, mark, following)

    def _up_next(self, file, mark, following):
        tag = following.getVideoInfoTag()
        name = f"S{tag.getSeason()} E{tag.getEpisode()} · {tag.getTitle()}"
        p = xbmc.Player()
        d = _open(UpNext, NEXT_XML, answer="")
        d.setProperty("name", name)
        left = UP_NEXT
        try:
            while not d.done:
                try:
                    if p.getPlayingFile() != file:
                        return
                    left = mark - p.getTime()
                except RuntimeError:  # reached the end: Kodi goes on to the next one itself
                    return
                if left > UP_NEXT + 1:  # went back in the episode: the card comes again later
                    return
                if left <= 0:
                    d.answer = "play"
                    break
                n = min(UP_NEXT, int(left) + 1)
                d.setProperty("count", str(n))
                d.setProperty("ring", f"{n:02d}")
                if not d.up:
                    d.show()
                    d.up = True
                xbmc.sleep(100)
            if d.answer in ("play", "stay"):
                self.answered = file
            if d.answer == "play":
                self.player.skip = {"finished": True}
            elif d.answer == "stay":
                self.player.stay = True
        finally:
            d.close()
        if d.answer in ("left", "right"):
            self.answered = file  # moving around in the episode: don't cover it again
            self._scrub(-1 if d.answer == "left" else 1)
