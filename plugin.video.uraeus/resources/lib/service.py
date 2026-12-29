"""Background service: publishes rows, keeps Trakt tokens fresh, refreshes widgets, scrobbles."""
import queue
import threading
import time
import urllib.parse

import xbmc

from . import cache, jellyfin, playerui, preview, rows, seasonrail, trakt
from . import player as yourplayer
from .common import home_get, home_set, log, setting_bool, setting_int


class Reporter:
    """Sends reports one at a time on its own thread. Kodi's player callbacks all run on the
    service thread, so a slow or unreachable server must never be waited on there: it would
    delay every later callback and lose the position Jellyfin needs."""

    def __init__(self, name):
        self.name = name
        self.q = queue.Queue()
        threading.Thread(target=self._run, name=name, daemon=True).start()

    def send(self, fn, *args):
        self.q.put((fn, args))

    def close(self):
        """Finish what is queued, then end. Kodi waits for every thread of a stopping add-on
        and kills it after 5 seconds, which also held up closing Kodi and updating Uraeus."""
        self.send(None)

    def _run(self):
        while True:
            fn, args = self.q.get()
            if fn is None:
                return
            try:
                fn(*args)
            except Exception as e:  # a failed report must not end the thread
                log(f"{self.name}: {e}")


class Player(xbmc.Player):
    """Reports Kodi/Jellyfin playback to Jellyfin and Trakt (streaming apps are outside Kodi)."""

    def __init__(self):
        super().__init__()
        self.body = None
        self.last = 0
        self.jf_id = ""
        self.jf_pos = 0.0
        self.jf_total = 0.0
        self.jf_sent = 0.0
        self.file = ""         # what is playing now
        self.reopen = False    # opened on top of another video: see reopen_cleanly
        self.wake = None       # (time of wake, file that was playing at sleep)
        self.skip = None       # set by the player's screens: go to the next episode
        self.stay = False      # Up next was answered with Back: stop at the end of this one
        self.screens = playerui.Screens(self)
        self.to_jellyfin = Reporter("jellyfin reports")
        self.to_trakt = Reporter("trakt reports")

    def _progress(self):
        try:
            total = self.getTotalTime()  # the time can be slightly below zero just after a start
            return max(0, round(100.0 * self.getTime() / total, 2)) if total else self.last
        except RuntimeError:
            return self.last

    def _build(self):
        if home_get("trailer.active"):  # a trailer, not something the customer watched
            return None
        if not (trakt.authed() and setting_bool("trakt_scrobble") and self.isPlayingVideo()):
            return None
        try:
            tag = self.getVideoInfoTag()
        except RuntimeError:  # stopped again already
            return None
        ids = {}
        for k in ("tmdb", "imdb", "tvdb"):
            v = tag.getUniqueID(k)
            if v:
                ids[k] = int(v) if v.isdigit() else v
        media = tag.getMediaType()
        if media == "movie" and ids:
            return {"movie": {"ids": ids}}
        if media == "episode":
            if ids:
                return {"episode": {"ids": ids}}
            if tag.getTVShowTitle() and tag.getSeason() >= 0:
                return {"show": {"title": tag.getTVShowTitle()},
                        "episode": {"season": tag.getSeason(), "number": tag.getEpisode()}}
        return None

    def _send(self, action):
        if self.body:
            b = dict(self.body, progress=self._progress() if action != "stop" else self.last)
            self.to_trakt.send(trakt.scrobble, action, b)

    # ---- Jellyfin progress (the customer's own library) ----
    def _jf_poll(self):
        try:
            self.jf_pos = max(0.0, self.getTime())
            self.jf_total = self.getTotalTime() or self.jf_total
        except RuntimeError:
            pass

    def _jf(self, event, paused=False):
        if self.jf_id:
            if event != "stop":
                self._jf_poll()
            self.jf_sent = time.time()
            self.to_jellyfin.send(jellyfin.report, event, self.jf_id, self.jf_pos, paused)

    def _jf_done(self):
        if self.jf_id:
            self._jf("stop")
            self.jf_id = ""
            self.to_jellyfin.send(self._refresh_rows)  # queued: runs after the server has the position

    def _refresh_rows(self):
        cache.delete_prefix("jf:lib")
        time.sleep(2)
        if not self.isPlaying():  # the next episode may be starting: leave the box alone then
            rows.publish(bump=True)

    def _finish(self):
        self._send("stop")
        self.body = None
        self._jf_done()

    def onAVStarted(self):
        if self.jf_id or self.body:  # Kodi went straight to another video without a stop
            self._finish()
        self.stay = False
        on_top = bool(self.file)  # no stop or end came first
        try:
            self.file = self.getPlayingFile()
        except RuntimeError:
            return
        if self.undo_wake_replay():
            return
        if on_top and jellyfin.item_id_from_url(self.file):
            self.reopen = True
            return
        home_set("jellyfin.playing", "")
        seasonrail.moving(False)
        self.jf_id = jellyfin.item_id_from_url(self.file)
        self.screens.load(self.jf_id)
        if self.jf_id or not home_get("trailer.active"):
            preview.release_mute()  # real playback: never inherit a trailer mute
        self.jf_pos = self.jf_total = 0.0
        self._jf("start")
        self.last = 0
        self.body = self._build()
        self._send("start")

    def onPlayBackPaused(self):
        self.last = self._progress()
        self._send("pause")
        self._jf("progress", paused=True)

    def onPlayBackResumed(self):
        self._send("start")
        self._jf("progress")

    def onPlayBackSeek(self, time_ms, offset_ms):
        self._jf("progress")

    def onPlayBackStopped(self):
        self.file = ""
        self._finish()

    def onPlayBackError(self):
        self.file = ""
        self._finish()

    def onPlayBackEnded(self):
        self.file = ""
        self.finished()
        self._finish()

    def finished(self):
        """Played to the end, or to the credits: counts as watched."""
        self.last = 100
        self.jf_pos = max(self.jf_pos, self.jf_total)

    def reopen_cleanly(self):
        """The next/previous button makes Kodi open one video on top of another. On the box the
        hardware decoder is then still busy, and the new episode has sound but no picture. Close
        it and open the same place in the queue again. Runs from the service loop."""
        if not self.reopen:
            return
        self.reopen = False
        log("reopening the episode after a skip")
        self._open_at(0)

    def next_episode(self):
        """Asked for by the Next episode tile or the Up next card. Runs from the service loop."""
        ask, self.skip = self.skip, None
        if ask:
            if ask["finished"]:
                self.finished()
            self._open_at(1)

    def _open_at(self, by):
        pl = xbmc.PlayList(xbmc.PLAYLIST_VIDEO)
        pos = pl.getposition() + by
        if pos < by or pos >= pl.size() or not self.isPlaying():
            return
        seasonrail.moving(True)
        self.stop()
        mon = xbmc.Monitor()
        for _ in range(40):
            if not self.isPlaying():
                break
            if mon.waitForAbort(0.1):
                return
        mon.waitForAbort(0.5)
        self.file = ""
        self.play(pl, startpos=pos)

    def tick(self):
        """Every second or so: remember the position, because it can't be read after a stop."""
        if not self.isPlayingVideo():
            return
        if self.body:
            self.last = self._progress()
        if self.jf_id:
            self._jf_poll()
            if time.time() - self.jf_sent >= 10:
                self._jf("progress", paused=xbmc.getCondVisibility("Player.Paused"))

    # ---- sleep and wake ----
    # Kodi reopens whatever was playing when the box went to sleep. The box
    # should come up on the home screen instead; Continue watching has the place.
    def undo_wake_replay(self):
        """Stop the video Kodi reopened by itself after a wake. True if it did."""
        if not self.wake or home_get("jellyfin.playing"):  # that flag: someone just pressed play
            return False
        since, was = self.wake
        if time.time() - since > 20 or not was:
            self.wake = None
            return False
        try:
            if self.getPlayingFile() != was:
                return False
        except RuntimeError:
            return False
        self.wake = None
        log("stopped the video Kodi reopened after sleep")
        self.stop()
        return True


class Monitor(xbmc.Monitor):
    def __init__(self, player):
        super().__init__()
        self.player = player
        self.slept_on = ""

    def onNotification(self, sender, method, data):
        if sender == "plugin.video.uraeus":  # the player's keys and tiles, see playerui.keymap_xml
            self.player.screens.command(method.split(".")[-1])
        elif method == "System.OnSleep":
            self.slept_on = self.player.file or self.slept_on
            home_set("slept", str(int(time.time())))
        elif method == "System.OnWake":
            self.player.wake = (time.time(), self.slept_on)
            self.slept_on = ""
            xbmc.executebuiltin("Dialog.Close(all,true)")
            xbmc.executebuiltin("ActivateWindow(home)")
            rows.publish("home", bump=True)


class Prefetch:
    """Warm the TMDb cache for the card that has focus, so opening its page reads from disk.
    Opening a title starts several plugin calls at once; without this each waits on TMDb."""

    DWELL = 0.4  # seconds on a card before fetching (scrolling past doesn't fetch)

    def __init__(self):
        self.seen, self.since, self.done, self.busy = None, 0.0, set(), False

    def tick(self, now):
        path = xbmc.getInfoLabel("ListItem.FileNameAndPath")
        if "action=open" not in path:
            self.seen = None
            return
        if path != self.seen:
            self.seen, self.since = path, now
            return
        if self.busy or now - self.since < self.DWELL:
            return
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(path).query))
        key = (q.get("type"), q.get("id"))
        if key in self.done or key[0] not in ("movie", "tv") or not key[1]:
            return
        self.done.add(key)
        if len(self.done) > 500:
            self.done = {key}
        self.busy = True
        threading.Thread(target=self._fetch, args=key, daemon=True).start()

    def _fetch(self, media, tmdb_id):
        try:
            from . import tmdb
            tmdb.details(media, tmdb_id)
        except Exception as e:
            log(f"prefetch {media}:{tmdb_id} failed: {e}")
        finally:
            self.busy = False


def run():
    log("service started")
    player = Player()
    monitor = Monitor(player)
    trakt.publish_state()
    yourplayer.publish_state()
    rows.publish(home_get("tab") or "home", bump=True)
    last_refresh = time.time()
    last_token = 0
    last_res = home_get("guires")
    pv = preview.Preview(player)
    pf = Prefetch()
    last_tick = last_pos = 0
    while not monitor.abortRequested():
        # fast loop for the watch preview; everything else still runs every 10 s
        if monitor.waitForAbort(0.25):
            break
        try:
            pv.tick()
        except Exception as e:  # never let a preview problem stop the service
            log(f"preview error: {e}")
        now = time.time()
        try:
            player.undo_wake_replay()
            player.reopen_cleanly()
            player.next_episode()
            player.screens.tick()
            if now - last_pos >= 1:
                last_pos = now
                player.tick()
        except Exception as e:
            log(f"player tick error: {e}")
        try:
            pf.tick(now)
        except Exception as e:
            log(f"prefetch error: {e}")
        if now - last_tick < 10:
            continue
        last_tick = now
        playerui.sync_keymap()  # follows a change of skin
        yourplayer.publish_state()  # follows settings edits and add-on removals
        res = home_get("guires")
        if res != last_res:
            # Kodi switched between the 1080p and 4K layouts: reload rows with matching artwork
            last_res = res
            log(f"interface is now {res or '?'}p, refreshing artwork")
            rows.publish(bump=True)
            home_set("info.rev", str(int(now)))
        if now - last_token > 6 * 3600:
            last_token = now
            if trakt.authed():
                trakt.refresh_if_needed()
            cache.prune()
        if now - last_refresh > setting_int("refresh_minutes", 30) * 60:
            last_refresh = now
            # Don't reload rows under someone who is actively browsing Home
            if xbmc.getCondVisibility("!Window.IsActive(home) | System.IdleTime(60)"):
                rows.publish(bump=True)
    preview.release_mute()  # never leave Kodi muted by a trailer when the service stops
    player.to_jellyfin.close()
    player.to_trakt.close()
    log("service stopped")
