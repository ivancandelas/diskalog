# SPDX-License-Identifier: GPL-2.0-or-later
"""Main window: disk tree on the left, contents or search results on the right."""
import os
from collections import OrderedDict

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango

from .. import export, legacy, scanner
from ..catalog import ARCHIVE, CONTAINERS, DIR, DISK, LINK, UNREADABLE, Catalog
from ..i18n import _, ngettext
from ..util import CatalogError, fold, format_date, format_size, natural_key
from . import volumes
from .app import EXTENSION
from .dialogs import (CategoriesDialog, PropertiesDialog, ScanDialog, confirm,
                      thumbnail_texture)
from .duplicates import DuplicatesDialog
from .tasks import TaskDialog, error_text, in_thread

SEARCH_LIMIT = 5000
MEDIA_ICONS = {"optical": "media-optical", "network": "folder-remote", "folder": "folder",
               "drive": "drive-harddisk"}


class Row(GObject.Object):
    """An entry of the list."""

    def __init__(self, node, icon, location=""):
        super().__init__()
        self.node, self.icon, self.location = node, icon, location


class TreeRow(GObject.Object):
    def __init__(self, node_id, name, has_subdirs, icon):
        super().__init__()
        self.node_id, self.name, self.has_subdirs, self.icon = node_id, name, has_subdirs, icon


def type_name(node):
    fixed = {DISK: _("Disk"), DIR: _("Folder"), LINK: _("Link"), UNREADABLE: _("Unreadable")}
    if node.kind in fixed:
        return fixed[node.kind]
    if node.mime:
        return Gio.content_type_get_description(node.mime)
    return _("Archive") if node.kind == ARCHIVE else _("File")


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app, catalog):
        settings = app.settings
        super().__init__(application=app, title="Diskalog",
                         default_width=int(settings.get("width", "1240")),
                         default_height=int(settings.get("height", "700")),
                         width_request=360, height_request=300)
        self.settings = settings
        self.catalog = None
        self.task = None
        self.current = None        # node shown in the list; None shows every disk
        self.searching = False
        self.search_serial = 0
        self.search_timer = 0
        self.icons = {}
        self.textures = OrderedDict()   # recent thumbnails
        self.syncing = False

        self._build()
        self._add_actions()
        self.connect("close-request", self._on_close)
        self._set_catalog(catalog)

    # Construction

    def _build(self):
        self.toasts = Adw.ToastOverlay()
        self.split = Adw.OverlaySplitView(min_sidebar_width=220, max_sidebar_width=340,
                                          sidebar_width_fraction=0.25)
        self.toasts.set_child(self.split)
        self.set_content(self.toasts)
        self.split.set_sidebar(self._build_sidebar())
        self.split.set_content(self._build_content())
        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 720sp"))
        narrow.add_setter(self.split, "collapsed", True)
        for key in ("type", "category", "description"):
            narrow.add_setter(self.columns[key], "visible", False)
        self.add_breakpoint(narrow)

    def _build_sidebar(self):
        self.tree_root = Gio.ListStore(item_type=TreeRow)
        self.tree_model = Gtk.TreeListModel.new(self.tree_root, False, False, self._tree_children)
        self.tree_selection = Gtk.SingleSelection(model=self.tree_model, autoselect=False,
                                                  can_unselect=True)
        self.tree_selection.connect("notify::selected", self._on_tree_selected)
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._tree_setup)
        factory.connect("bind", self._tree_bind)
        self.tree = Gtk.ListView(model=self.tree_selection, factory=factory,
                                 css_classes=["navigation-sidebar"])
        self.tree.update_property([Gtk.AccessibleProperty.LABEL], [_("Disks")])

        header = Adw.HeaderBar(title_widget=Adw.WindowTitle(title=_("Disks")))
        add = Gtk.Button(icon_name="list-add-symbolic", tooltip_text=_("Add Disk"),
                         action_name="win.add-disk")
        header.pack_start(add)
        view = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=self.tree, vexpand=True))
        view.add_top_bar(header)
        return view

    def _build_content(self):
        self.title = Adw.WindowTitle(title="Diskalog")
        header = Adw.HeaderBar(title_widget=self.title)
        sidebar_button = Gtk.ToggleButton(icon_name="sidebar-show-symbolic",
                                          tooltip_text=_("Show Disks"))
        self.split.bind_property(
            "show-sidebar", sidebar_button, "active",
            GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE)
        header.pack_start(sidebar_button)
        header.pack_start(Gtk.Button(icon_name="go-up-symbolic", tooltip_text=_("Up"),
                                     action_name="win.go-up"))
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", primary=True,
                                       tooltip_text=_("Main Menu"), menu_model=self._main_menu()))
        self.search_button = Gtk.ToggleButton(icon_name="system-search-symbolic",
                                              tooltip_text=_("Search"))
        header.pack_end(self.search_button)
        self.grid_button = Gtk.ToggleButton(icon_name="view-grid-symbolic",
                                            tooltip_text=_("Show as Thumbnails"),
                                            active=self.settings.get("view") == "grid")
        self.grid_button.connect("toggled", self._on_view)
        header.pack_end(self.grid_button)

        self.breadcrumb = Gtk.Box(spacing=2, margin_start=6, margin_end=6)
        self.crumb_scroll = Gtk.ScrolledWindow(
            child=self.breadcrumb, vscrollbar_policy=Gtk.PolicyType.NEVER,
            hscrollbar_policy=Gtk.PolicyType.EXTERNAL)
        self.stack = Gtk.Stack(vexpand=True)
        self.stack.add_named(Gtk.ScrolledWindow(child=self._build_list()), "list")
        self.stack.add_named(Gtk.ScrolledWindow(child=self._build_grid()), "grid")
        welcome = Adw.StatusPage(
            icon_name="drive-harddisk-symbolic", title=_("No Disks Yet"),
            description=_("Scan a disk or folder to browse and search it later, "
                          "even when it is disconnected."))
        buttons = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                          halign=Gtk.Align.CENTER)
        buttons.append(Gtk.Button(label=_("Add Disk…"), action_name="win.add-disk",
                                  css_classes=["pill", "suggested-action"]))
        buttons.append(Gtk.Button(label=_("Import Old Catalog…"), css_classes=["pill"],
                                  action_name="win.import"))
        welcome.set_child(buttons)
        self.stack.add_named(welcome, "welcome")
        self.stack.add_named(Adw.StatusPage(icon_name="folder-symbolic",
                                            title=_("Empty Folder")), "empty")
        self.stack.add_named(Adw.StatusPage(
            icon_name="system-search-symbolic", title=_("No Results"),
            description=_("Try other words or fewer filters.")), "no-results")
        self.stack.add_named(Adw.StatusPage(
            icon_name="system-search-symbolic", title=_("Search the Catalog"),
            description=_("Type something or choose a category.")), "search")

        self.status = Gtk.Label(xalign=0, margin_start=12, margin_end=12, margin_top=6,
                                margin_bottom=6, ellipsize=Pango.EllipsizeMode.END,
                                css_classes=["dim-label", "caption", "numeric"])
        view = Adw.ToolbarView(content=self.stack, top_bar_style=Adw.ToolbarStyle.RAISED_BORDER)
        view.add_top_bar(header)
        view.add_top_bar(self._build_search())
        view.add_top_bar(self.crumb_scroll)
        view.add_bottom_bar(self.status)
        return view

    def _build_search(self):
        self.search_entry = Gtk.SearchEntry(hexpand=True, placeholder_text=_("Search all disks"))
        self.search_entry.connect("search-changed", self._queue_search)
        self.search_mode = Gtk.DropDown.new_from_strings(
            [_("Contains"), _("Wildcards (*, ?)"), _("Regular expression")])
        self.search_field = Gtk.DropDown.new_from_strings(
            [_("In the name"), _("In description and details"), _("Everywhere")])
        self.search_kind = Gtk.DropDown.new_from_strings(
            [_("Files and folders"), _("Only files"), _("Only folders")])
        self.search_category = Gtk.DropDown.new_from_strings([_("Any category")])
        self.search_disk = Gtk.DropDown.new_from_strings([_("All disks")])
        self.search_case = Gtk.ToggleButton(label="Aa", tooltip_text=_("Match case and accents"))
        self.search_case.connect("toggled", self._queue_search)
        filters = Gtk.Box(spacing=6)
        for dropdown in (self.search_mode, self.search_field, self.search_kind,
                         self.search_category, self.search_disk):
            dropdown.connect("notify::selected", self._queue_search)
            filters.append(dropdown)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        line = Gtk.Box(spacing=6)
        line.append(self.search_entry)
        line.append(self.search_case)
        box.append(line)
        box.append(Gtk.ScrolledWindow(child=filters, vscrollbar_policy=Gtk.PolicyType.NEVER,
                                      propagate_natural_height=True))
        clamp = Adw.Clamp(child=box, maximum_size=1000, tightening_threshold=1000, hexpand=True)
        self.search_bar = Gtk.SearchBar(child=clamp)
        self.search_bar.connect_entry(self.search_entry)
        self.search_bar.bind_property(
            "search-mode-enabled", self.search_button, "active",
            GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE)
        self.search_bar.connect("notify::search-mode-enabled", self._on_search_mode)
        return self.search_bar

    def _build_list(self):
        self.store = Gio.ListStore(item_type=Row)
        self.selection = Gtk.MultiSelection(model=self.store)
        self.selection.connect("selection-changed", lambda *_a: self._update_status())
        self.list = Gtk.ColumnView(model=self.selection, show_column_separators=False,
                                   css_classes=["data-table"])
        self.list.connect("activate", self._on_activate)
        self.columns = {}
        self.sort_keys = {
            "name": lambda r: natural_key(r.node.name), "size": lambda r: r.node.size,
            "date": lambda r: r.node.mtime or 0, "type": lambda r: fold(type_name(r.node)),
            "category": lambda r: fold(r.node.category),
            "description": lambda r: fold(r.node.description),
            "location": lambda r: natural_key(r.location)}
        for key, title, text, width in (
                ("name", _("Name"), None, 0),
                ("location", _("Location"), lambda r: r.location, 170),
                ("size", _("Size"), lambda r: format_size(r.node.size)
                    if r.node.kind not in (LINK, UNREADABLE) else "", 95),
                ("date", _("Modified"), lambda r: format_date(r.node.mtime), 145),
                ("type", _("Type"), lambda r: type_name(r.node), 125),
                ("category", _("Category"), lambda r: r.node.category or "", 110),
                ("description", _("Description"), lambda r: r.node.description or "", 160)):
            factory = Gtk.SignalListItemFactory()
            factory.connect("setup", self._cell_setup, key)
            factory.connect("bind", self._cell_bind, text)
            column = Gtk.ColumnViewColumn(title=title, factory=factory, resizable=True,
                                          sorter=Gtk.CustomSorter(), expand=key == "name")
            if width:
                column.set_fixed_width(width)
            self.columns[key] = column
            self.list.append_column(column)
        self.columns["location"].set_visible(False)
        self.list.sort_by_column(self.columns["name"], Gtk.SortType.ASCENDING)
        self.list.get_sorter().connect("changed", lambda *_a: self._fill(list(self.store)))
        return self.list

    def _build_grid(self):
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._tile_setup)
        factory.connect("bind", self._tile_bind)
        self.grid = Gtk.GridView(model=self.selection, factory=factory, max_columns=12,
                                 enable_rubberband=True)
        self.grid.connect("activate", self._on_activate)
        return self.grid

    def _main_menu(self):
        menu = Gio.Menu()
        for section in (
                [(_("New Catalog…"), "win.new-catalog"), (_("Open Catalog…"), "win.open-catalog"),
                 (_("Import Old Catalog…"), "win.import")],
                [(_("Export to CSV…"), "win.export::csv"),
                 (_("Export to HTML…"), "win.export::html")],
                [(_("Find Duplicates…"), "win.duplicates"), (_("Categories…"), "win.categories")],
                [(_("About Diskalog"), "app.about")]):
            part = Gio.Menu()
            for label, action in section:
                part.append(label, action)
            menu.append_section(None, part)
        return menu

    def _add_actions(self):
        self.actions = {}
        # Actions on entries receive a node id; 0 means the selection or the current folder.
        for name, kind, callback in (
                ("add-disk", None, lambda _p: self._add_disk()),
                ("search", None, lambda _p: self._show_search()),
                ("go-up", None, lambda _p: self._go_up()),
                ("new-catalog", None, lambda _p: self._new_catalog()),
                ("open-catalog", None, lambda _p: self._choose_catalog()),
                ("import", None, lambda _p: self._import()),
                ("export", "s", self._export),
                ("categories", None, lambda _p: CategoriesDialog(self, self._reload).present(self)),
                ("duplicates", None, lambda _p: DuplicatesDialog(self).present(self)),
                ("properties", "x", self._properties),
                ("open-file", "x", self._open_file),
                ("copy-path", "x", self._copy_path),
                ("show-location", "x", self._show_location),
                ("update-disk", "x", self._update_disk),
                ("delete-disk", "x", self._delete_disk)):
            action = Gio.SimpleAction.new(name, GLib.VariantType.new(kind) if kind else None)
            action.connect("activate", lambda _a, value, call=callback:
                           call(value.unpack() if value else None))
            self.add_action(action)
            self.actions[name] = action

    # Catalog files

    def _set_catalog(self, catalog):
        if self.catalog:
            self.catalog.close()
        self.catalog = catalog
        for name in ("add-disk", "search", "go-up", "import", "export", "categories",
                     "duplicates"):
            self.actions[name].set_enabled(catalog is not None)
        self.search_button.set_sensitive(catalog is not None)
        self.search_bar.set_search_mode(False)
        self.current = None
        if catalog:
            self.settings.set("catalog", catalog.path.resolve())
            self.title.set_title(catalog.path.stem)
            self._reload()

    def open_catalog(self, path, create=False):
        if self.task:
            return
        try:
            self._set_catalog(Catalog(path, create=create))
        except (CatalogError, OSError) as error:
            self.show_error(str(error))

    def _file_dialog(self, title, on_path, save_name=None, patterns=()):
        dialog = Gtk.FileDialog(title=title)
        if patterns:
            only = Gtk.FileFilter(name=_("Diskalog catalogs"))
            for pattern in patterns:
                only.add_pattern(pattern)
            every = Gtk.FileFilter(name=_("All files"))
            every.add_pattern("*")
            filters = Gio.ListStore(item_type=Gtk.FileFilter)
            filters.append(only)
            filters.append(every)
            dialog.set_filters(filters)

        def finished(_dialog, result):
            try:
                file = (dialog.save_finish if save_name else dialog.open_finish)(result)
            except GLib.Error:
                return
            if file.get_path():
                on_path(file.get_path())
        if save_name:
            dialog.set_initial_name(save_name)
            dialog.save(self, None, finished)
        else:
            dialog.open(self, None, finished)

    def _new_catalog(self):
        def create(path):
            if not path.endswith(EXTENSION):
                path += EXTENSION
            self.open_catalog(path, create=True)
        self._file_dialog(_("New Catalog"), create, _("Catalog") + EXTENSION)

    def _choose_catalog(self):
        self._file_dialog(_("Open Catalog"), self.open_catalog, patterns=("*" + EXTENSION, "*.gtktalog"))

    def _import(self):
        self._file_dialog(_("Import Old Catalog"), self.import_file)

    def import_file(self, path):
        def done(count):
            self.toast(ngettext("%d disk imported", "%d disks imported", count) % count)
            self._reload()
        TaskDialog(self, _("Importing"), lambda catalog, progress, cancelled:
                   legacy.import_catalog(catalog, path, progress, cancelled), done)

    def _export(self, kind):
        write = {"csv": export.to_csv, "html": export.to_html}[kind]

        def chosen(path):
            TaskDialog(self, _("Exporting"), lambda catalog, progress, cancelled:
                       write(catalog, path, None, progress, cancelled),
                       lambda _r: self.toast(_("Exported to %s") % os.path.basename(path)))
        self._file_dialog(_("Export"), chosen, f"{self.catalog.path.stem}.{kind}")

    # Disks

    def _add_disk(self):
        ScanDialog(self, self.scan).present(self)

    def _update_disk(self, node_id):
        node = self.catalog.node(node_id)
        disk = self.catalog.disk(node.disk_id)
        ScanDialog(self, lambda *args: self.scan(*args, disk_id=disk.id), disk).present(self)

    def scan(self, volume, name, options, eject=False, disk_id=None):
        def work(catalog, progress, cancelled):
            return scanner.scan(catalog, volume.path, name, media=volume.media, uuid=volume.uuid,
                                disk_id=disk_id, progress=progress, cancelled=cancelled,
                                **options)

        def done(result):
            parts = [ngettext("%d file cataloged", "%d files cataloged", result.files)
                     % result.files]
            if result.errors:
                parts.append(ngettext("%d could not be read", "%d could not be read",
                                      result.errors) % result.errors)
            if result.lost_annotations:
                parts.append(ngettext("%d note removed with its file",
                                      "%d notes removed with their files",
                                      result.lost_annotations) % result.lost_annotations)
            self.toast(" · ".join(parts))
            self.search_bar.set_search_mode(False)
            self.current = result.node_id
            self._reload()
            if eject and volume.mount:
                volumes.eject(volume.mount, lambda error: self.toast(
                    _("Could not eject: %s") % error if error
                    else _("You can remove “%s”") % volume.name))
        TaskDialog(self, _("Scanning “%s”") % name, work, done)

    def _delete_disk(self, node_id):
        node = self.catalog.node(node_id)

        def delete():
            def done(_result):
                self.current = None
                self._reload()
                self.toast(_("“%s” was removed from the catalog") % node.name)
            TaskDialog(self, _("Removing “%s”") % node.name,
                       lambda catalog, _p, _c: catalog.delete_disk(node.disk_id), done,
                       cancellable=False)
        confirm(self, _("Remove “%s” from the Catalog?") % node.name,
                _("Its categories and descriptions will be lost. "
                  "The files on the disk itself are not touched."), _("Remove"), delete)

    # Tree

    def _icon(self, node):
        if node.kind == DISK:
            disk = self.catalog.disk(node.disk_id)
            return Gio.ThemedIcon.new(MEDIA_ICONS.get(disk.media, "drive-harddisk"))
        key = node.mime if node.kind not in (DIR, LINK, UNREADABLE) else node.kind
        if node.kind == ARCHIVE:
            key = ARCHIVE
        if key not in self.icons:
            names = {DIR: "folder", LINK: "emblem-symbolic-link", UNREADABLE: "dialog-error",
                     ARCHIVE: "package-x-generic", None: "text-x-generic"}
            self.icons[key] = (Gio.ThemedIcon.new(names[key]) if key in names
                               else Gio.content_type_get_icon(key))
        return self.icons[key]

    def _tree_rows(self, node_id):
        media = {d.node_id: d.media for d in self.catalog.disks()} if node_id is None else {}
        rows = []
        for child, name, kind, has_subdirs in sorted(self.catalog.subdirs(node_id),
                                                     key=lambda r: natural_key(r[1])):
            icon = {DIR: "folder-symbolic", ARCHIVE: "package-x-generic-symbolic"}.get(
                kind) or MEDIA_ICONS.get(media.get(child), "drive-harddisk") + "-symbolic"
            rows.append(TreeRow(child, name, has_subdirs, icon))
        return rows

    def _tree_children(self, row):
        if not row.has_subdirs:
            return None
        store = Gio.ListStore(item_type=TreeRow)
        store.splice(0, 0, self._tree_rows(row.node_id))
        return store

    def _tree_setup(self, _factory, item):
        box = Gtk.Box(spacing=8)
        box.append(Gtk.Image())
        box.append(Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END))
        expander = Gtk.TreeExpander(child=box)
        item.set_child(expander)
        click = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)
        click.connect("pressed", lambda g, _n, x, y: item.get_item() and self._popup(
            expander, x, y, self.catalog.node(item.get_item().get_item().node_id)))
        expander.add_controller(click)

    def _tree_bind(self, _factory, item):
        tree_row = item.get_item()
        row = tree_row.get_item()
        expander = item.get_child()
        expander.set_list_row(tree_row)
        image = expander.get_child().get_first_child()
        image.set_from_icon_name(row.icon)
        image.get_next_sibling().set_label(row.name)
        expander.set_tooltip_text(row.name)

    def _on_tree_selected(self, *_args):
        selected = self.tree_selection.get_selected_item()
        if self.syncing or selected is None:
            return
        self.go_to(selected.get_item().node_id, sync_tree=False)

    def _sync_tree(self):
        """Expand and select the current folder in the tree."""
        self.syncing = True
        try:
            position = 0
            found = Gtk.INVALID_LIST_POSITION
            chain = self.catalog.ancestors(self.current)
            for depth, (node_id, _name) in enumerate(chain):
                row = self.tree_model.get_item(position)
                while row and row.get_depth() >= depth and (
                        row.get_depth() > depth or row.get_item().node_id != node_id):
                    position += 1
                    row = self.tree_model.get_item(position)
                if not row or row.get_depth() < depth:
                    break
                found = position
                if depth < len(chain) - 1:
                    row.set_expanded(True)
                    position += 1
            self.tree_selection.set_selected(found)
            if found != Gtk.INVALID_LIST_POSITION:
                self.tree.scroll_to(found, Gtk.ListScrollFlags.NONE, None)
        finally:
            self.syncing = False

    # List

    def _cell_setup(self, _factory, item, key):
        label = Gtk.Label(xalign=1 if key == "size" else 0, ellipsize=Pango.EllipsizeMode.END)
        if key in ("size", "date"):
            label.add_css_class("numeric")
        if key == "location":
            label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        cell = label
        if key == "name":
            cell = Gtk.Box(spacing=8)
            cell.append(Gtk.Image())
            cell.append(label)
        item.set_child(cell)
        click = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)
        click.connect("pressed", self._on_cell_menu, item)
        cell.add_controller(click)

    def _cell_bind(self, _factory, item, text):
        row, cell = item.get_item(), item.get_child()
        if text is None:
            image = cell.get_first_child()
            image.set_from_gicon(row.icon)
            image.get_next_sibling().set_label(row.node.name)
            cell.set_tooltip_text(row.node.name)
        else:
            cell.set_label(text(row))
            cell.set_tooltip_text(text(row) or None)

    def _tile_setup(self, _factory, item):
        image = Gtk.Image(pixel_size=128, margin_top=6)
        label = Gtk.Label(ellipsize=Pango.EllipsizeMode.MIDDLE, max_width_chars=14, lines=2,
                          wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, justify=Gtk.Justification.CENTER)
        tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_bottom=6)
        tile.append(image)
        tile.append(label)
        item.set_child(tile)
        click = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)
        click.connect("pressed", self._on_cell_menu, item)
        tile.add_controller(click)

    def _tile_bind(self, _factory, item):
        row, tile = item.get_item(), item.get_child()
        image = tile.get_first_child()
        texture = self._thumbnail(row.node)
        if texture:
            image.set_from_paintable(texture)
            image.set_pixel_size(128)
        else:
            image.set_from_gicon(row.icon)
            image.set_pixel_size(96)
        image.set_size_request(128, 128)
        image.get_next_sibling().set_label(row.node.name)
        tile.set_tooltip_text("\n".join(t for t in (row.node.name, row.location) if t))

    def _thumbnail(self, node):
        if node.id not in self.textures:
            self.textures[node.id] = thumbnail_texture(self.catalog, node)
            if len(self.textures) > 500:
                self.textures.popitem(last=False)
        self.textures.move_to_end(node.id)
        return self.textures[node.id]

    def _on_view(self, button):
        self.settings.set("view", "grid" if button.get_active() else "list")
        if self.stack.get_visible_child_name() in ("list", "grid"):
            self._show_items()

    def _show_items(self):
        self.stack.set_visible_child_name("grid" if self.grid_button.get_active() else "list")

    def _scroll_to(self, position, flags=Gtk.ListScrollFlags.NONE):
        self.list.scroll_to(position, None, flags, None)
        self.grid.scroll_to(position, flags, None)

    def _on_cell_menu(self, gesture, _n, x, y, item):
        if item.get_item() is None:
            return
        if not self.selection.is_selected(item.get_position()):
            self.selection.select_item(item.get_position(), True)
        selected = self._selected_nodes()
        self._popup(gesture.get_widget(), x, y, selected[0], len(selected) > 1)

    def _popup(self, widget, x, y, node, several=False):
        def item(label, action, node_id=node.id):
            entry = Gio.MenuItem.new(label, None)
            entry.set_action_and_target_value(f"win.{action}", GLib.Variant("x", node_id))
            return entry
        menu = Gio.Menu()
        first = Gio.Menu()
        if not several:
            if self._real_path(node):
                first.append_item(item(_("Open"), "open-file"))
            if self.searching:
                first.append_item(item(_("Show in Its Folder"), "show-location"))
            first.append_item(item(_("Copy Path"), "copy-path"))
        first.append_item(item(_("Properties…"), "properties", 0 if several else node.id))
        menu.append_section(None, first)
        if node.kind == DISK and not several:
            second = Gio.Menu()
            second.append_item(item(_("Update…"), "update-disk"))
            second.append_item(item(_("Remove from Catalog…"), "delete-disk"))
            menu.append_section(None, second)
        popover = Gtk.PopoverMenu.new_from_model(menu)
        popover.set_parent(widget)
        popover.set_has_arrow(False)
        popover.set_halign(Gtk.Align.START)
        rectangle = Gdk.Rectangle()
        rectangle.x, rectangle.y, rectangle.width, rectangle.height = int(x), int(y), 1, 1
        popover.set_pointing_to(rectangle)
        # The action runs after "closed", so the popover is released a moment later.
        popover.connect("closed", lambda p: GLib.idle_add(lambda: p.unparent()))
        popover.popup()
        self.popover = popover

    def _selected_nodes(self):
        chosen = self.selection.get_selection()
        return [self.store.get_item(chosen.get_nth(i)).node for i in range(chosen.get_size())]

    def _rows(self, nodes):
        """List rows. For search results, also where each one is."""
        locations = {}

        def location(node_id):
            if node_id is None:
                return ""
            if node_id not in locations:
                locations[node_id] = "/".join(n for _i, n in self.catalog.ancestors(node_id))
            return locations[node_id]
        return [Row(n, self._icon(n), location(n.parent_id) if self.searching else "")
                for n in nodes]

    def _fill(self, rows):
        """Show rows in the order chosen in the column headers, folders first."""
        sorter = self.list.get_sorter()
        column = sorter.get_primary_sort_column()
        key = next((k for k, c in self.columns.items() if c == column), "name")
        rows.sort(key=self.sort_keys["name"])
        rows.sort(key=self.sort_keys[key],
                  reverse=sorter.get_primary_sort_order() == Gtk.SortType.DESCENDING)
        rows.sort(key=lambda r: r.node.kind not in (DISK, DIR))
        self.store.splice(0, self.store.get_n_items(), rows)
        self._update_status()

    def _update_status(self, note=""):
        chosen = self.selection.get_selection()
        count = chosen.get_size()
        if count > 1:
            size = sum(n.size for n in self._selected_nodes())
            text = ngettext("%d selected", "%d selected", count) % count
        else:
            count = self.store.get_n_items()
            size = sum(r.node.size for r in self.store) if not self.searching else 0
            text = ngettext("%d item", "%d items", count) % count
        if size:
            text += " · " + format_size(size)
        if self.searching and self.store.get_n_items() >= SEARCH_LIMIT:
            text += " · " + _("there are more results, narrow the search")
        self.status.set_label(text)

    def _on_activate(self, _view, position):
        node = self.store.get_item(position).node
        if node.kind in CONTAINERS:
            self.go_to(node.id)
        else:
            self._properties(node.id)

    # Navigation

    def go_to(self, node_id, sync_tree=True):
        self.current = node_id
        if self.search_bar.get_search_mode():
            self.search_bar.set_search_mode(False)   # reloads the list
        else:
            self._load_list()
        if sync_tree:
            self._sync_tree()

    def _go_up(self):
        if self.searching:
            self.search_bar.set_search_mode(False)
        elif self.current is not None:
            self.go_to(self.catalog.node(self.current).parent_id)

    def _load_list(self):
        if self.current is not None and self.catalog.node(self.current) is None:
            self.current = None
        self.columns["location"].set_visible(False)
        nodes = self.catalog.children(self.current)
        self._fill(self._rows(nodes))
        if nodes:
            self._show_items()
            self._scroll_to(0)
        else:
            self.stack.set_visible_child_name("welcome" if self.current is None else "empty")
        self._load_breadcrumb()

    def _load_breadcrumb(self):
        while child := self.breadcrumb.get_first_child():
            self.breadcrumb.remove(child)
        chain = [(None, _("All disks")), *self.catalog.ancestors(self.current)]
        for index, (node_id, name) in enumerate(chain):
            if index:
                self.breadcrumb.append(Gtk.Label(label="/", css_classes=["dim-label"]))
            button = Gtk.Button(label=name, css_classes=["flat"], can_shrink=False)
            button.connect("clicked", lambda _b, target=node_id: self.go_to(target))
            self.breadcrumb.append(button)
        adjustment = self.crumb_scroll.get_hadjustment()
        GLib.idle_add(lambda: adjustment.set_value(adjustment.get_upper()))
        self.crumb_scroll.set_visible(not self.searching)

    def _reload(self):
        """Refresh everything after the catalog changed."""
        if self.current is not None and self.catalog.node(self.current) is None:
            self.current = None
        self.textures.clear()
        self.syncing = True
        self.tree_root.splice(0, self.tree_root.get_n_items(), self._tree_rows(None))
        self.syncing = False
        self._load_filters()
        if self.searching:
            self._search()
        else:
            self._load_list()
        self._sync_tree()

    # Search

    def _show_search(self):
        self.search_bar.set_search_mode(True)
        self.search_entry.grab_focus()

    def _load_filters(self):
        self.filter_categories = [(None, _("Any category"))] + [
            (i, n) for i, n, _used in self.catalog.categories()]
        self.filter_disks = [(None, _("All disks"))] + [
            (d.id, d.name) for d in self.catalog.disks()]
        for dropdown, values, attribute in (
                (self.search_category, self.filter_categories, "category_choice"),
                (self.search_disk, self.filter_disks, "disk_choice")):
            chosen = getattr(self, attribute, None)
            setattr(self, attribute, None)
            dropdown.set_model(Gtk.StringList.new([n for _i, n in values]))
            ids = [i for i, _n in values]
            dropdown.set_selected(ids.index(chosen) if chosen in ids else 0)
            setattr(self, attribute, chosen if chosen in ids else None)

    def _on_search_mode(self, *_args):
        self.searching = self.search_bar.get_search_mode()
        self.search_serial += 1
        self.crumb_scroll.set_visible(not self.searching)
        if self.searching:
            self.selection.unselect_all()
            self._search()
        elif self.catalog:
            self._load_list()

    def _queue_search(self, *_args):
        if not self.searching:
            return
        if self.search_timer:
            GLib.source_remove(self.search_timer)
        self.search_timer = GLib.timeout_add(150, self._search)

    def _search(self):
        if self.search_timer:
            GLib.source_remove(self.search_timer)
            self.search_timer = 0
        if not self.searching:
            return GLib.SOURCE_REMOVE
        self.search_serial += 1
        serial = self.search_serial

        def pick(dropdown, values):
            index = dropdown.get_selected()
            return values[index][0] if index < len(values) else None
        self.category_choice = pick(self.search_category, self.filter_categories)
        self.disk_choice = pick(self.search_disk, self.filter_disks)
        query = {
            "text": self.search_entry.get_text().strip(),
            "mode": ("contains", "glob", "regex")[self.search_mode.get_selected()],
            "field": ("name", "text", "all")[self.search_field.get_selected()],
            "kind": (None, "files", "dirs")[self.search_kind.get_selected()],
            "category_id": self.category_choice, "disk_id": self.disk_choice,
            "case_sensitive": self.search_case.get_active(), "limit": SEARCH_LIMIT}
        self.columns["location"].set_visible(True)
        if not query["text"] and query["category_id"] is None:
            self._fill([])
            self.stack.set_visible_child_name("search")
            return GLib.SOURCE_REMOVE
        path = self.catalog.path

        def work():
            with Catalog(path) as catalog:
                return catalog.search(**query)

        def done(nodes, error):
            if serial != self.search_serial:
                return
            self._fill(self._rows(nodes or []))
            if nodes:
                self._show_items()
            else:
                self.stack.set_visible_child_name("no-results")
            if error:
                self.status.set_label(error_text(error))
        in_thread(work, done)
        return GLib.SOURCE_REMOVE

    # Actions on entries

    def _targets(self, node_id):
        if node_id:
            return [self.catalog.node(node_id)]
        nodes = self._selected_nodes()
        if not nodes and self.current is not None and not self.searching:
            nodes = [self.catalog.node(self.current)]
        return nodes

    def _properties(self, node_id):
        nodes = self._targets(node_id) if self.catalog else []
        # Read again: the list may be older than the last change.
        nodes = [n for n in (self.catalog.node(n.id) for n in nodes) if n]
        if nodes:
            PropertiesDialog(self, nodes, self._reload).present(self)

    def _real_path(self, node):
        """Path of an entry on the connected disk, or None."""
        base = volumes.current_path(self.catalog.disk(node.disk_id))
        if not base:
            return None
        path = os.path.join(base, *(n for _i, n in self.catalog.ancestors(node.id)[1:]))
        return path if os.path.exists(path) else None

    def _open_file(self, node_id):
        path = self._real_path(self.catalog.node(node_id))
        if not path:
            self.show_error(_("The disk is not connected or the file is gone."))
            return

        def opened(launcher, result):
            try:
                launcher.launch_finish(result)
            except GLib.Error as error:
                if not error.matches(Gtk.dialog_error_quark(), Gtk.DialogError.DISMISSED):
                    self.show_error(error.message)
        Gtk.FileLauncher.new(Gio.File.new_for_path(path)).launch(self, None, opened)

    def _copy_path(self, node_id):
        chain = self.catalog.ancestors(node_id)
        path = f"{chain[0][1]}:/" + "/".join(n for _i, n in chain[1:])
        self.get_clipboard().set(path)
        self.toast(_("Copied: %s") % path)

    def _show_location(self, node_id):
        node = self.catalog.node(node_id)
        self.go_to(node.parent_id)
        for position, row in enumerate(self.store):
            if row.node.id == node_id:
                self._scroll_to(position, Gtk.ListScrollFlags.SELECT)
                break

    # Messages and closing

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=text, use_markup=False, timeout=5))

    def show_error(self, text):
        dialog = Adw.AlertDialog(heading=_("Something Went Wrong"), body=text)
        dialog.add_response("close", _("Close"))
        dialog.present(self)

    def _on_close(self, *_args):
        if self.task:
            self.toast(_("Cancel the current task before closing."))
            return True
        if not self.is_maximized():
            self.settings.set("width", self.get_width())
            self.settings.set("height", self.get_height())
        self.search_serial += 1
        if self.catalog:
            self.catalog.close()
            self.catalog = None
        return False
