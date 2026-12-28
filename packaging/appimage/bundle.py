#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Runs inside the container: gather Diskalog and its libraries into an AppImage."""
import glob
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ID = "io.github.ivancandelas.Diskalog"
LIB = Path("/usr/lib/x86_64-linux-gnu")
APP = Path("/tmp/AppDir")
USR = APP / "usr"
LIBS = USR / "lib/libs"

# Taken from the host: the C library, graphics drivers and what they share with us.
HOST_LIBRARIES = re.compile(r"""(ld-linux.*|linux-vdso|libc|libm|libdl|libpthread|librt|libresolv
    |libutil|libstdc\+\+|libgcc_s|libGL|libEGL|libGLX|libGLdispatch|libGLESv2|libOpenGL|libgbm
    |libdrm.*|libX11.*|libxcb(-dri2|-dri3|-glx)?|libwayland-.*|libz|libexpat|libfontconfig|libfreetype
    |libasound|libpulse.*|libjack)\.so.*""", re.X)
TYPELIBS = """GLib-2.0 GObject-2.0 Gio-2.0 GModule-2.0 GioUnix-2.0 GLibUnix-2.0 Gtk-4.0 Gdk-4.0
    GdkWayland-4.0 GdkX11-4.0 Gsk-4.0 Graphene-1.0 Adw-1 Pango-1.0 PangoCairo-1.0 PangoFc-1.0
    PangoFT2-1.0 HarfBuzz-0.0 GdkPixbuf-2.0 cairo-1.0 freetype2-2.0 fontconfig-2.0 xlib-2.0
    Poppler-0.18 Gst-1.0 GstBase-1.0 GstPbutils-1.0 GstTag-1.0 GstVideo-1.0 GstAudio-1.0""".split()
GST_PLUGINS = """coreelements playback typefindfunctions videoconvertscale videorate app gio
    audioconvert audioresample audioparsers isomp4 matroska avi flv ogg theora vorbis opus vpx
    jpeg png wavparse flac id3demux id3tag apetag icydemux mpegtsdemux mpegpsdemux videoparsersbad
    asf mpg123 libav deinterlace pbtypes autodetect subparse rawparse""".split()


def run(*command, **kwargs):
    return subprocess.run(command, check=True, text=True, **kwargs)


def copy(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    if Path(source).is_dir():
        shutil.copytree(source, target, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__"))
    else:
        shutil.copy2(source, target)
    return target


def main():
    version = re.search(r'__version__ = "(.*)"', Path("/src/diskalog/__init__.py").read_text())[1]
    roots = []   # files whose libraries are needed

    # Python
    python = f"python{sys.version_info.major}.{sys.version_info.minor}"
    roots.append(copy(os.path.realpath("/usr/bin/python3"), USR / "bin/python3"))
    copy(f"/usr/lib/{python}", USR / "lib" / python)
    for name in ("test", "idlelib", "tkinter", "lib2to3", "ensurepip", "turtledemo", "pydoc_data",
                 "sitecustomize.py"):
        path = USR / "lib" / python / name
        shutil.rmtree(path) if path.is_dir() else path.unlink(missing_ok=True)
    for config in (USR / "lib" / python).glob("config-*"):
        shutil.rmtree(config)
    code = USR / "lib/diskalog"
    copy("/src/diskalog", code / "diskalog")
    for name in ("gi", "cairo", "PIL", "mutagen"):
        copy(f"/usr/lib/python3/dist-packages/{name}", code / name)
    roots += [p for base in (USR / "lib" / python, code) for p in base.rglob("*.so")]

    # Libraries used through introspection, or loaded by name
    for name in TYPELIBS:
        found = [p for p in (LIB / "girepository-1.0" / f"{name}.typelib",
                             Path("/usr/lib/girepository-1.0") / f"{name}.typelib") if p.exists()]
        if not found:
            print("typelib not found:", name)
            continue
        copy(found[0], USR / "lib/girepository-1.0" / found[0].name)
        for library in re.findall(rb"lib[\w+.-]+\.so\.[\d.]+", found[0].read_bytes()):
            if (LIB / library.decode()).exists():
                roots.append(LIB / library.decode())
    roots.append(LIB / "libarchive.so.13")

    # Modules
    for name in GST_PLUGINS:
        plugin = LIB / f"gstreamer-1.0/libgst{name}.so"
        if plugin.exists():
            roots.append(copy(plugin, USR / "lib/gstreamer-1.0" / plugin.name))
        else:
            print("plugin not found:", name)
    scanner = glob.glob(f"{LIB}/gstreamer1.0/gstreamer-1.0/gst-plugin-scanner")[0]
    roots.append(copy(scanner, USR / "lib/gst-plugin-scanner"))
    for module in (LIB / "gio/modules").glob("*.so"):
        roots.append(copy(module, USR / "lib/gio-modules" / module.name))
    run("/usr/lib/x86_64-linux-gnu/glib-2.0/gio-querymodules", str(USR / "lib/gio-modules"))
    loaders = LIB / "gdk-pixbuf-2.0"
    for loader in loaders.glob("*/loaders/*.so"):
        roots.append(copy(loader, USR / "lib/pixbuf-loaders" / loader.name))
    roots.append(copy(loaders / "gdk-pixbuf-query-loaders", USR / "bin/gdk-pixbuf-query-loaders"))

    # Every library they need. ldd already lists the indirect ones.
    needed = {}
    for root in roots:
        if str(root).startswith(str(LIB)):
            needed[Path(root).name] = root
        for name, path in re.findall(r"(\S+) => (/\S+)", run("ldd", str(root),
                                                             capture_output=True).stdout):
            needed[name] = path
    for library in needed.values():   # gvfs keeps some in its own folder
        assert Path(library).exists(), library
    LIBS.mkdir(parents=True, exist_ok=True)
    for name, path in needed.items():
        if not HOST_LIBRARIES.fullmatch(name):
            shutil.copy2(os.path.realpath(path), LIBS / name)

    # RPATH instead of LD_LIBRARY_PATH, which other programs would inherit.
    for path in [*LIBS.iterdir(), *(r for r in roots if str(r).startswith(str(APP)))]:
        relative = os.path.relpath(LIBS, path.parent)
        run("patchelf", "--force-rpath", "--set-rpath", f"$ORIGIN/{relative}", str(path))

    # Data
    run("make", "-s", "-C", "/src", "install", "DESTDIR=/tmp/stage", "PREFIX=/usr")
    copy("/tmp/stage/usr/share", USR / "share")
    shutil.rmtree(USR / "share/diskalog-app")
    schemas = USR / "share/glib-2.0/schemas"
    schemas.mkdir(parents=True)
    for schema in glob.glob("/usr/share/glib-2.0/schemas/*.xml"):
        shutil.copy2(schema, schemas)
    run("glib-compile-schemas", str(schemas))
    copy("/usr/share/icons/Adwaita", USR / "share/icons/Adwaita")
    for name in ("packages", ):
        copy(f"/usr/share/mime/{name}", USR / "share/mime" / name)
    run("update-mime-database", str(USR / "share/mime"))
    shutil.copy2(f"/src/diskalog/icons/hicolor/scalable/apps/{ID}.svg", APP / f"{ID}.svg")
    shutil.copy2(f"/src/data/{ID}.desktop", APP / f"{ID}.desktop")
    copy("/src/packaging/appimage/AppRun", APP / "AppRun").chmod(0o755)
    shutil.copy2("/src/COPYING", APP / "COPYING")

    output = f"/dist/Diskalog-{version}-x86_64.AppImage"
    run("appimagetool", "--appimage-extract-and-run", "--no-appstream", str(APP), output,
        env={**os.environ, "ARCH": "x86_64", "VERSION": version})
    if os.environ.get("OWNER"):
        run("chown", os.environ["OWNER"], output)
    run("du", "-sh", output, str(LIBS), str(USR / "share"))


if __name__ == "__main__":
    main()
