# Diskalog

*[Español](README.es.md)*

[![Tests](https://github.com/ivancandelas/diskalog/actions/workflows/tests.yml/badge.svg)](https://github.com/ivancandelas/diskalog/actions/workflows/tests.yml)

Catalog your disks (USB, external, CD/DVD, folders, network drives) and browse and search them
while they are disconnected. It continues the idea of GTKtalog (1999–2005) with Python, GTK 4,
libadwaita and SQLite.

![Contents of a disk](docs/browse.png)

- Search by words, wildcards or regular expressions, in names, descriptions and details.
- Categories and descriptions, kept when a disk is updated.
- Looks inside zip, tar, 7z, rar, cab, deb, rpm and iso files.
- Details and thumbnails of photos, video and PDF; details of music.
- Finds duplicates between disks, even if none of them is connected.
- Imports the catalogs of the original GTKtalog (formats 3 and 4.0). Exports to CSV and HTML.
- English, Spanish, French, German, Italian and Brazilian Portuguese.

## Install

Download the AppImage (runs without installing) or the Flatpak from the
[latest release](https://github.com/ivancandelas/diskalog/releases/latest).

### From the source code

Requires Python 3.12, PyGObject, GTK 4.14 and libadwaita 1.5 or later. On Ubuntu 24.04:

    sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1

Optional, for details, thumbnails and more archive types:

    sudo apt install python3-pil python3-mutagen gir1.2-gst-plugins-base-1.0 \
        gstreamer1.0-libav gir1.2-poppler-0.18 python3-gi-cairo libarchive13t64

Then:

    ./diskalog-run    # run without installing
    make install      # install in ~/.local (PREFIX=... for another place)

The catalog is saved automatically, in `~/.local/share/diskalog/` unless you choose another file.

Duplicates by content compare fingerprints. For files over 768 kB these only cover the start,
middle and end, so a match is almost certain but not a proof: compare the files before deleting
anything important.

## Development

    make check          # tests (the interface ones need xvfb and dbus-run-session)
    make translations   # update po/ and compile the translations
    make flatpak        # dist/*.flatpak (needs the org.gnome.Platform//49 runtime)
    make appimage       # dist/*.AppImage (needs docker)
    make release VERSION=1.2.3   # version, commit and tag; pushing the tag publishes it

Translations other than Spanish have not been reviewed by native speakers. Corrections are
welcome in `po/`.

## Credits and license

Diskalog is by [Ivan Candelas](https://github.com/ivancandelas), based on the
[original GTKtalog](https://www.nongnu.org/gtktalog/) by Mathieu Villegas and Yves Mettier. It is
written from scratch: it takes from the original the idea and the reading of its catalogs.

License: GPL 2 or later (see `COPYING`).
