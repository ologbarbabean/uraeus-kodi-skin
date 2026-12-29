"""Trailers (autoplay removed 2026-12-14 because it slowed page loads).

A trailer plays only when someone presses the Trailer button on a title's page, full screen.

Mute: a button on the page mutes TRAILERS only, and the choice sticks (across titles and
restarts) until someone unmutes. Kodi has no per-stream mute, so while a muted trailer plays
Kodi's sound is muted, and it is unmuted the moment the trailer stops. Uraeus only ever
unmutes what it muted itself (marker file), and it unmutes before any other playback starts,
so content is never silenced. A box whose owner muted Kodi themselves is left alone.

The skin reads, on the Home window:
  uraeus.preview.muted   "true" when trailers are muted (drives the button label)

Trailers are YouTube videos, played by the official plugin.video.youtube add-on.
Nothing here is Android-specific, so it behaves the same on LibreELEC.
"""
import json
import os
import xbmc

from .common import PROFILE, home_get, home_set, log

YOUTUBE = "plugin.video.youtube"
PREFS = os.path.join(PROFILE, "trailer.json")       # {"muted": bool}
OURS = os.path.join(PROFILE, "trailer_muted_kodi")  # exists while Uraeus has Kodi muted


# ---------------------------------------------------------------- mute (trailers only)

def trailers_muted():
    try:
        with open(PREFS, encoding="utf-8") as f:
            return bool(json.load(f).get("muted"))
    except (OSError, ValueError):
        return False


def _kodi_muted():
    return xbmc.getCondVisibility("Player.Muted")


def _rpc_mute(on):
    xbmc.executeJSONRPC(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "Application.SetMute",
                                    "params": {"mute": bool(on)}}))


def _quiet_youtube():
    """The YouTube add-on asks 'Configure settings?' on its first run, which would pop up over a
    title page. Trailers need no YouTube settings, so mark its setup wizard as done."""
    try:
        import xbmcaddon
        yt = xbmcaddon.Addon("plugin.video.youtube")
        if yt.getSetting("kodion.setup_wizard") != "false":
            yt.setSetting("kodion.setup_wizard", "false")
    except Exception as e:  # not installed yet, or a future version renamed the setting
        log(f"youtube wizard not changed: {e}")


def start_trailer(url, windowed=True):
    """Play a trailer (the Trailer button), honouring the trailer mute."""
    _quiet_youtube()
    home_set("trailer.active", "1")
    if trailers_muted():
        mute_kodi_for_trailer()
    xbmc.executebuiltin(f"PlayMedia({url},noresume,1)" if windowed else f"PlayMedia({url},noresume)")


def mute_kodi_for_trailer():
    if not _kodi_muted():
        _rpc_mute(True)
        open(OURS, "w").close()


def release_mute():
    """Undo our mute (and only ours)."""
    home_set("trailer.active", "")
    if os.path.exists(OURS):
        try:
            os.remove(OURS)
        except OSError:
            pass
        if _kodi_muted():
            _rpc_mute(False)


def toggle_mute():
    """The page's Mute/Unmute button. Applies right away to a trailer that is playing."""
    muted = not trailers_muted()
    with open(PREFS, "w", encoding="utf-8") as f:
        json.dump({"muted": muted}, f)
    home_set("preview.muted", "true" if muted else "")
    if home_get("trailer.active"):
        if muted:
            mute_kodi_for_trailer()
        else:
            release_mute()
    return muted


# ---------------------------------------------------------------- service housekeeping

class Preview:
    """Runs in the service: releases the trailer mute once a trailer stops."""

    def __init__(self, player):
        self.player = player
        release_mute()      # a crash or restart mid-trailer must not leave Kodi muted
        home_set("preview.muted", "true" if trailers_muted() else "")
        home_set("preview.state", "")

    def tick(self):
        if not self.player.isPlaying() and home_get("trailer.active"):
            release_mute()
