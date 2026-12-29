"""Any web address Uraeus shows comes with a QR code and a short, typeable form (house rule,
2026-12-09). One dialog for all of them: Trakt sign-in, sign-up prompts, setup.

The layout is the skin's Uraeus_Link.xml. Under another skin, callers fall back to plain
Kodi dialogs with the short link in the text.
"""
import hashlib
import os

import xbmc
import xbmcgui
import xbmcvfs

from . import qr
from .common import ADDON, log

XML = "Uraeus_Link.xml"
BTN_IDS = (10, 11, 12)
CANCELLED = -1


def short_url(url):
    """'https://www.netflix.com/signup/' -> 'netflix.com/signup' (what people type)."""
    s = url.split("://", 1)[-1]
    if s.startswith("www."):
        s = s[4:]
    return s.rstrip("/")


def full_url(url):
    return url if "://" in url else "https://" + url


def qr_path(url):
    """PNG of the QR code for url, cached in the add-on profile."""
    folder = xbmcvfs.translatePath(ADDON.getAddonInfo("profile") + "qr/")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, hashlib.sha1(url.encode()).hexdigest()[:16] + ".png")
    if not os.path.exists(path):
        qr.png_file(url, path, box=10, border=3)
    return path


def available():
    return xbmc.getSkinDir() == "skin.uraeus"


class LinkDialog(xbmcgui.WindowXMLDialog):
    """Properties: title, body, code, short, qr, button labels. result = button index or -1."""

    def __init__(self, *args, **kwargs):
        self.props = kwargs.pop("props")
        self.buttons = kwargs.pop("buttons")
        self.result = CANCELLED
        self.closed = False
        super().__init__(*args, **kwargs)

    def onInit(self):
        for k, v in self.props.items():
            self.setProperty(k, v)
        for i, label in enumerate(self.buttons):
            self.setProperty("button%d" % (i + 1), label)
        # the buttons only show once Kodi has seen their labels, and an unseen button can't take
        # focus: without this the dialog opened with nothing focused (seen on the box)
        want = BTN_IDS[0] if self.buttons else 9
        for _ in range(20):
            self.setFocusId(want)
            xbmc.sleep(50)
            try:
                if self.getFocusId() == want:
                    break
            except RuntimeError:
                pass

    def onClick(self, control_id):
        if control_id in BTN_IDS:
            self.result = BTN_IDS.index(control_id)
            self.close_dialog()

    def onAction(self, action):
        if action.getId() in (xbmcgui.ACTION_NAV_BACK, xbmcgui.ACTION_PREVIOUS_MENU):
            self.close_dialog()

    def close_dialog(self):
        self.closed = True
        self.close()

    def set_progress(self, percent, text=""):
        self.setProperty("progress", str(int(percent)))
        self.setProperty("progress_text", text)


def build(title, body, url, code="", buttons=(), caption="Scan with your phone camera"):
    url = full_url(url)
    try:
        qr_png = qr_path(url)
    except Exception as e:  # never block a sign-in over the picture
        log(f"QR code failed: {e}")
        qr_png = ""
    props = {"title": title, "body": body, "code": code, "short": short_url(url),
             "qr": qr_png, "caption": caption if qr_png else ""}
    return LinkDialog(XML, ADDON.getAddonInfo("path"), "Default", "1080i",
                      props=props, buttons=list(buttons)[:3])


def ask(title, body, url, buttons, code=""):
    """Blocking: show the link and buttons; returns the button index or -1 (back)."""
    if not available():
        text = f"{body}[CR][CR][B]{short_url(full_url(url))}[/B]"
        if len(buttons) >= 3:
            r = xbmcgui.Dialog().yesnocustom(title, text, customlabel=buttons[2],
                                             nolabel=buttons[1], yeslabel=buttons[0])
            return {1: 0, 0: 1, 2: 2}.get(r, CANCELLED)
        if len(buttons) == 2:
            return 0 if xbmcgui.Dialog().yesno(title, text, nolabel=buttons[1], yeslabel=buttons[0]) else 1
        xbmcgui.Dialog().ok(title, text)
        return 0
    d = build(title, body, url, code=code, buttons=buttons)
    d.doModal()
    r = d.result
    del d
    return r
