# SPDX-License-Identifier: GPL-2.0-or-later
"""Files that are repeated, also between disks that are not connected."""
from gi.repository import Adw, Gio, GLib, GObject, Gtk, Pango

from ..catalog import Catalog
from ..i18n import _, ngettext
from ..util import format_date, format_size
from .tasks import error_text, in_thread

MODES = ("name", "content")
SIZES = (1, 1_000_000, 10_000_000, 100_000_000)


class Item(GObject.Object):
    """The heading of a group, or one of its copies."""

    def __init__(self, title, subtitle, node=None):
        super().__init__()
        self.title, self.subtitle, self.node = title, subtitle, node


class DuplicatesDialog(Adw.Dialog):
    def __init__(self, window):
        super().__init__(title=_("Duplicates"), content_width=860, content_height=640)
        self.window = window
        self.serial = 0

        self.mode = Gtk.DropDown.new_from_strings(
            [_("Same name and size"), _("Same content")])
        self.size = Gtk.DropDown.new_from_strings(
            [_("Any size")] + [_("Over %s") % format_size(s) for s in SIZES[1:]])
        self.between = Gtk.CheckButton(label=_("Only between different disks"), active=True)
        for widget, signal in ((self.mode, "notify::selected"), (self.size, "notify::selected"),
                               (self.between, "toggled")):
            widget.connect(signal, self._load)
        filters = Gtk.Box(spacing=12, margin_start=12, margin_end=12, margin_bottom=6)
        for widget in (self.mode, self.size, self.between):
            filters.append(widget)

        self.store = Gio.ListStore(item_type=Item)
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._setup)
        factory.connect("bind", self._bind)
        self.list = Gtk.ListView(model=Gtk.NoSelection(model=self.store), factory=factory,
                                 single_click_activate=True)
        self.list.connect("activate", self._on_activate)
        self.stack = Gtk.Stack()
        self.stack.add_named(Gtk.ScrolledWindow(child=self.list), "list")
        spinner = Gtk.Spinner(spinning=True, width_request=32, height_request=32,
                              halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        self.stack.add_named(spinner, "loading")
        self.empty = Adw.StatusPage(icon_name="edit-copy-symbolic", title=_("No Duplicates"))
        self.stack.add_named(self.empty, "empty")
        self.status = Gtk.Label(xalign=0, margin_start=12, margin_end=12, margin_top=6,
                                margin_bottom=6, ellipsize=Pango.EllipsizeMode.END,
                                css_classes=["dim-label", "caption"])
        view = Adw.ToolbarView(content=self.stack, top_bar_style=Adw.ToolbarStyle.RAISED_BORDER)
        view.add_top_bar(Adw.HeaderBar())
        view.add_top_bar(Gtk.ScrolledWindow(child=filters, vscrollbar_policy=Gtk.PolicyType.NEVER))
        view.add_bottom_bar(self.status)
        self.set_child(view)
        self._load()

    def _load(self, *_args):
        self.serial += 1
        serial, path = self.serial, self.window.catalog.path
        mode = MODES[self.mode.get_selected()]
        between, size = self.between.get_active(), SIZES[self.size.get_selected()]
        self.stack.set_visible_child_name("loading")
        self.status.set_label("")

        def work():
            with Catalog(path) as catalog:
                groups, more = catalog.duplicates(mode, between, size)
                places = {}

                def place(node_id):
                    if node_id not in places:
                        places[node_id] = "/".join(n for _i, n in catalog.ancestors(node_id))
                    return places[node_id]
                missing = [d.name for d in catalog.disks() if not d.fingerprints]
                return ([(g, [place(n.parent_id) for n in g]) for g in groups], more,
                        missing if mode == "content" else [])

        def done(result, error):
            if serial != self.serial:
                return
            if error:
                self.status.set_label(error_text(error))
                self.stack.set_visible_child_name("empty")
            else:
                self._show(*result)
        in_thread(work, done)

    def _show(self, groups, more, missing):
        items, wasted = [], 0
        for nodes, places in groups:
            extra = nodes[0].size * (len(nodes) - 1)
            wasted += extra
            copies = ngettext("%d copy", "%d copies", len(nodes)) % len(nodes)
            items.append(Item(nodes[0].name,
                              f"{copies} · {format_size(nodes[0].size)}"))
            for node, place in zip(nodes, places):
                title = f"{place}/{node.name}"
                items.append(Item(title, format_date(node.mtime), node))
        self.store.splice(0, self.store.get_n_items(), items)
        parts = []
        if groups:
            parts.append(ngettext("%d repeated file", "%d repeated files", len(groups))
                         % len(groups))
            parts.append(_("%s in extra copies") % format_size(wasted))
        if more:
            parts.append(_("only the largest are shown"))
        if missing:
            names = ", ".join(missing[:5]) + ("…" if len(missing) > 5 else "")
            parts.append(_("Not compared, because they were scanned without fingerprints: %s")
                         % names)
        self.status.set_label(" · ".join(parts))
        self.status.set_tooltip_text(" · ".join(parts))
        self.stack.set_visible_child_name("list" if groups else "empty")
        if groups:
            self.list.scroll_to(0, Gtk.ListScrollFlags.NONE, None)

    def _setup(self, _factory, item):
        box = Gtk.Box(spacing=12, margin_top=3, margin_bottom=3, margin_end=12)
        box.append(Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.MIDDLE))
        box.append(Gtk.Label(css_classes=["dim-label", "numeric"]))
        item.set_child(box)

    def _bind(self, _factory, item):
        entry, box = item.get_item(), item.get_child()
        title = box.get_first_child()
        title.set_label(entry.title)
        title.set_css_classes([] if entry.node else ["heading"])
        title.get_next_sibling().set_label(entry.subtitle)
        box.set_margin_start(24 if entry.node else 6)
        box.set_margin_top(3 if entry.node else 12)
        box.set_tooltip_text(_("Show in Its Folder") if entry.node else None)
        item.set_activatable(entry.node is not None)

    def _on_activate(self, _list, position):
        node = self.store.get_item(position).node
        if node:
            self.close()
            GLib.idle_add(lambda: self.window._show_location(node.id) and False)
