# SPDX-License-Identifier: GPL-2.0-or-later
"""Run long work in a thread behind a progress dialog that can be cancelled."""
import threading
import time
import traceback

from gi.repository import Adw, GLib, Gtk, Pango

from ..catalog import Catalog
from ..i18n import _, ngettext
from ..util import Cancelled, CatalogError


def error_text(error):
    if isinstance(error, CatalogError):
        return str(error)
    traceback.print_exception(error)
    return _("Unexpected error: %s") % error


def in_thread(work, done):
    """Call work() in a thread, then done(result, error) in the main loop."""
    def run():
        result = error = None
        try:
            result = work()
        except Exception as problem:
            error = problem
        GLib.idle_add(done, result, error)
    threading.Thread(target=run, daemon=True).start()


class TaskDialog(Adw.Dialog):
    """work(catalog, progress, cancelled) runs with its own catalog connection.

    done(result) is called only on success; failures are shown by the window.
    Quick work never shows the dialog. A dialog closed while it is still opening
    would stay on screen, so once shown it is kept for a moment.
    """

    SHOW_AFTER = 300
    KEEP_FOR = 0.6

    def __init__(self, window, title, work, done, cancellable=True):
        super().__init__(title=title, content_width=420, can_close=False)
        self.window, self.done = window, done
        self.cancel = threading.Event()
        self.last_report = 0
        self.shown_at = None

        self.bar = Gtk.ProgressBar(pulse_step=0.08)
        self.count = Gtk.Label(xalign=0, css_classes=["numeric"])
        self.path = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE,
                              css_classes=["dim-label", "caption"])
        self.button = Gtk.Button(label=_("Cancel"), halign=Gtk.Align.CENTER, css_classes=["pill"],
                                 visible=cancellable)
        self.button.connect("clicked", self._on_cancel)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=12,
                      margin_bottom=24, margin_start=24, margin_end=24)
        for child in (self.bar, self.count, self.path, self.button):
            box.append(child)
        view = Adw.ToolbarView(content=box)
        view.add_top_bar(Adw.HeaderBar(show_end_title_buttons=False,
                                       show_start_title_buttons=False))
        self.set_child(view)

        path = window.catalog.path
        window.task = self
        self.pulse = GLib.timeout_add(100, self._pulse)
        self.timer = GLib.timeout_add(self.SHOW_AFTER, self._show_dialog)

        def run():
            with Catalog(path) as catalog:
                return work(catalog, self._progress, self.cancel.is_set)
        in_thread(run, self._finished)

    def _show_dialog(self):
        self.timer = 0
        self.shown_at = time.monotonic()
        self.present(self.window)
        return GLib.SOURCE_REMOVE

    def _pulse(self):
        self.bar.pulse()
        return GLib.SOURCE_CONTINUE

    def _progress(self, count, path):
        now = time.monotonic()
        if now - self.last_report > 0.1:
            self.last_report = now
            GLib.idle_add(self._show, count, path)

    def _show(self, count, path):
        self.count.set_label(ngettext("%d item", "%d items", count) % count)
        self.path.set_label(path)

    def _on_cancel(self, *_args):
        self.cancel.set()
        self.button.set_sensitive(False)
        self.button.set_label(_("Cancelling…"))

    def _finished(self, result, error):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0
        if self.shown_at is not None:
            remaining = self.shown_at + self.KEEP_FOR - time.monotonic()
            if remaining > 0:
                GLib.timeout_add(int(remaining * 1000) + 1, self._finished, result, error)
                return GLib.SOURCE_REMOVE
            self.force_close()
        GLib.source_remove(self.pulse)
        self.window.task = None
        if isinstance(error, Cancelled):
            self.window.toast(_("Cancelled. The catalog was not changed."))
        elif error:
            self.window.show_error(error_text(error))
        else:
            self.done(result)
        return GLib.SOURCE_REMOVE
