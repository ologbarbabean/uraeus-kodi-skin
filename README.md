# Uraeus for Kodi

A remote-first, poster-style Kodi setup in gold and black, built for Android TV boxes. It has two parts, and you need both:

- `skin.uraeus`: the skin (layouts, fonts and artwork).
- `plugin.video.uraeus`: the add-on that fills it. It provides the content rows, title pages, sign-in screens and the season rail (seasons and episodes on one screen), and it opens titles in the streaming apps you have.

Uraeus doesn't host or provide any video. It plays your own Jellyfin library and opens apps you already use.

## Requirements

- Kodi 21 (Omega). Tested on Kodi 21.3 for Android.

## Install

1. Download this repository (*Code > Download ZIP*) and unzip it.
2. Make two zips: one of the `plugin.video.uraeus` folder and one of the `skin.uraeus` folder. Zip the folder itself, so that each zip contains, for example, `skin.uraeus/addon.xml`. The zip GitHub gives you can't be installed in Kodi directly.
3. Copy both zips to the device.
4. In Kodi, turn on *Settings > System > Add-ons > Unknown sources*. Kodi blocks zip installs until you do. It lets any zip add-on be installed, so you can turn it off again afterwards.
5. In Kodi's add-on browser, choose *Install from zip file* and install `plugin.video.uraeus` **first**. Without it, Kodi refuses the skin.
6. Install `skin.uraeus` the same way. Answer *Yes* when Kodi asks whether to switch to the skin, and *Yes* again to keep it.

On Android, Kodi also needs permission to manage all files. Without it, Kodi closes with "Permission denied".

## Set up

No keys are included, so add your own in the Uraeus settings:

- **Movies and shows:** a TMDb API key or read access token, under *General*. It's free from themoviedb.org (*Settings > API*).
- **Trakt (optional):** the client ID of your own Trakt app, under *Advanced*. Then choose *Sign in to Trakt*.
- **Your own library (optional):** choose *Connect a Jellyfin server*.

## Editing the skin

Edit the layouts in `skin.uraeus/1080p`. `skin.uraeus/2160p` is generated from them.

## License

Code: Apache-2.0 (see `LICENSE`). Fonts in `skin.uraeus/fonts`: SIL Open Font License 1.1 (see the `OFL-*.txt` files).

This product uses the TMDB API but is not endorsed or certified by TMDB. It is not affiliated with Trakt, Jellyfin or any streaming service.
