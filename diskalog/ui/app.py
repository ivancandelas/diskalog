# SPDX-License-Identifier: GPL-2.0-or-later
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from .. import APP_ID, __version__, bundle  # noqa: E402
from ..catalog import Catalog  # noqa: E402
from ..i18n import _  # noqa: E402
from ..util import CatalogError  # noqa: E402

EXTENSION = ".diskalog"
WEBSITE = "https://github.com/ivancandelas/diskalog"


class Settings:
    """A tiny key file: only the last catalog and the window size."""

    def __init__(self):
        config = Path(GLib.get_user_config_dir())
        self.path = config / "diskalog" / "settings.ini"
        self.file = GLib.KeyFile()
        # The first builds were called GTKtalog: keep using the catalog opened with them.
        for path in (self.path, config / "gtktalog" / "settings.ini"):
            try:
                self.file.load_from_file(str(path), GLib.KeyFileFlags.NONE)
                break
            except GLib.Error:
                pass

    def get(self, key, default=""):
        try:
            return self.file.get_string("main", key)
        except GLib.Error:
            return default

    def set(self, key, value):
        self.file.set_string("main", key, str(value))
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.file.save_to_file(str(self.path))
        except (OSError, GLib.Error):
            pass


def default_catalog_path():
    name = _("My catalog")
    return Path(GLib.get_user_data_dir()) / "diskalog" / (name + EXTENSION)


class Application(Adw.Application):
    def __init__(self, **kwargs):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_OPEN, **kwargs)
        GLib.set_application_name("Diskalog")
        self.settings = Settings()

    def do_startup(self):
        Adw.Application.do_startup(self)
        icons = Path(__file__).parent.parent / "icons"
        Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(str(icons))
        Gtk.Window.set_default_icon_name(APP_ID)
        bundle.restore_environment()
        for name, callback, accels in (
                ("quit", lambda *_a: self._quit(), ["<Primary>q"]),
                ("about", self._about, [])):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.add_action(action)
            self.set_accels_for_action(f"app.{name}", accels)
        for action, accels in {
                "win.search": ["<Primary>f"], "win.add-disk": ["<Primary>n"],
                "win.open-catalog": ["<Primary>o"], "win.go-up": ["<Alt>Up"],
                "win.properties(int64 0)": ["<Alt>Return", "F2"]}.items():
            self.set_accels_for_action(action, accels)

    def _open_initial(self):
        """The last catalog used, or the default one, created the first time."""
        last = self.settings.get("catalog")
        error = None
        if last:
            try:
                return Catalog(last), None
            except CatalogError as problem:
                error = str(problem)
        path = default_catalog_path()
        return Catalog(path, create=not path.exists()), error

    def _window(self):
        if self.props.active_window:
            return self.props.active_window
        from .window import MainWindow
        error = None
        try:
            catalog, error = self._open_initial()
        except (CatalogError, OSError) as problem:
            catalog, error = None, str(problem)
        window = MainWindow(self, catalog)
        if error:
            window.show_error(error)
        return window

    def do_activate(self):
        self._window().present()

    def do_open(self, files, _count, _hint):
        window = self._window()
        window.present()
        window.open_catalog(files[0].get_path())

    def _quit(self):
        for window in self.get_windows():
            window.close()

    def _about(self, *_args):
        about = Adw.AboutDialog(
            application_name="Diskalog", application_icon=APP_ID, version=__version__,
            comments=_("Catalog your disks and browse them while they are disconnected.\n\n"
                       "Based on the original GTKtalog (1999–2005)."),
            website=WEBSITE, issue_url=WEBSITE + "/issues",
            developers=["Ivan Candelas https://github.com/ivancandelas"],
            copyright="© 2026 Ivan Candelas", license_type=Gtk.License.GPL_2_0)
        about.add_credit_section(_("Original GTKtalog"), [
            "Mathieu Villegas", "Yves Mettier", "https://www.nongnu.org/gtktalog/"])
        about.present(self.props.active_window)
