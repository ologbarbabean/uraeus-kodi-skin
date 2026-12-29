# Uraeus skin for Kodi

`skin.uraeus` is a remote-first, poster-style Kodi skin in gold and black, built for Android TV boxes.

**This repository can't be installed on its own.** The skin needs the companion add-on `plugin.video.uraeus`, which is not published yet. Without it, Kodi refuses the install with "The dependency on plugin.video.uraeus version ... could not be satisfied".

The plugin fills the content rows, title pages and sign-in screens, including the season rail (seasons and episodes on one screen) and the Episodes button that opens it.

## Requirements

- Kodi 21 (Omega). Tested on Kodi 21.3 for Android.
- `plugin.video.uraeus`, in the version listed in `skin.uraeus/addon.xml` or newer.

## Install

Only possible if you already have `plugin.video.uraeus`.

1. In Kodi, turn on *Settings > System > Add-ons > Unknown sources*. Kodi blocks zip installs until you do. It lets any zip add-on be installed, so you can turn it off again afterwards.
2. Install `plugin.video.uraeus` first.
3. Zip the `skin.uraeus` folder itself, so that the zip contains `skin.uraeus/addon.xml`.
4. Copy the zip to the device. In Kodi's add-on browser, choose *Install from zip file* and pick it.
5. Answer *Yes* when Kodi asks whether to switch to the skin, and *Yes* again to keep it.

On Android, Kodi also needs permission to manage all files. Without it, Kodi closes with "Permission denied".

## Editing the skin

Edit the layouts in `skin.uraeus/1080p`. `skin.uraeus/2160p` is generated from them.

## License

Code: Apache-2.0 (see `LICENSE`). Fonts in `skin.uraeus/fonts`: SIL Open Font License 1.1 (see the `OFL-*.txt` files).
