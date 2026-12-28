# SPDX-License-Identifier: GPL-2.0-or-later
"""Environment of the AppImage.

Its launcher sets variables that point to the bundled libraries. They must not
reach the programs of the system that Diskalog opens, so once everything is
loaded they get their original values back.
"""
import os

_bundled = None


def environment():
    """Environment for our own helper processes."""
    return dict(_bundled if _bundled is not None else os.environ)


def restore_environment():
    global _bundled
    names = os.environ.get("DISKALOG_BUNDLE_VARS", "").split()
    if not names or _bundled is not None:
        return
    # GLib reads these variables the first time they are needed: do that now.
    from gi.repository import GdkPixbuf, Gio
    Gio.SettingsSchemaSource.get_default()
    Gio.VolumeMonitor.get()
    Gio.content_type_guess_for_tree(Gio.File.new_for_path("/"))
    GdkPixbuf.Pixbuf.get_formats()
    _bundled = dict(os.environ)
    del os.environ["DISKALOG_BUNDLE_VARS"]
    for name in names:
        original = os.environ.pop(f"DISKALOG_HOST_{name}", None)
        if original is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = original
