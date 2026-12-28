# SPDX-License-Identifier: GPL-2.0-or-later
import os

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from ..catalog import CONTAINERS, DISK, UNCHANGED
from ..details import describe
from ..i18n import _, ngettext
from ..util import CatalogError, format_date, format_size
from . import volumes


def thumbnail_texture(catalog, node):
    data = catalog.thumbnail(node.id) if node.kind not in CONTAINERS else None
    if not data:
        return None
    try:
        return Gdk.Texture.new_from_bytes(GLib.Bytes.new(data))
    except GLib.Error:
        return None


def _form(dialog, content, action_label, on_action):
    """Put content in a dialog with Cancel and a suggested action in its header."""
    header = Adw.HeaderBar(show_end_title_buttons=False, show_start_title_buttons=False)
    cancel = Gtk.Button(label=_("Cancel"))
    cancel.connect("clicked", lambda *_a: dialog.close())
    accept = Gtk.Button(label=action_label, css_classes=["suggested-action"])
    accept.connect("clicked", lambda *_a: on_action())
    header.pack_start(cancel)
    header.pack_end(accept)
    view = Adw.ToolbarView(content=content)
    view.add_top_bar(header)
    dialog.set_child(view)
    dialog.set_default_widget(accept)
    return accept


class ScanDialog(Adw.Dialog):
    """Choose what to scan. Also used to update a disk already in the catalog."""

    def __init__(self, window, on_accept, disk=None):
        super().__init__(title=_("Update Disk") if disk else _("Add Disk"), content_width=500)
        self.window, self.on_accept, self.disk = window, on_accept, disk
        self.choice = self.eject = self.accept = None
        self.typed_name = disk is not None

        page = Adw.PreferencesPage()
        self.sources = Adw.PreferencesGroup(
            title=_("Where to read from"),
            description=_("Categories and descriptions are kept for the files that still exist.")
            if disk else None)
        self.first_check = None
        current = volumes.current_path(disk) if disk else None
        for volume in volumes.mounted():
            self._add_row(volume, selected=volume.path == current)
        self.folder_row = Adw.ActionRow(title=_("Choose Folder…"), activatable=True)
        self.folder_row.add_prefix(Gtk.Image(icon_name="folder-open-symbolic"))
        self.folder_row.connect("activated", self._choose_folder)
        self.sources.add(self.folder_row)
        page.add(self.sources)

        options = Adw.PreferencesGroup()
        self.name = Adw.EntryRow(title=_("Disk name"), activates_default=True)
        self.name.connect("changed", self._on_name)
        self.eject = Adw.SwitchRow(title=_("Eject when finished"), sensitive=False)
        options.add(self.name)
        options.add(self.eject)
        page.add(options)
        reading = Adw.PreferencesGroup(title=_("What to read"))
        self.options = {}
        for key, title, subtitle, default in (
                ("read_archives", _("Look inside archives"),
                 _("Lists the contents of zip, tar, 7z, rar, deb, rpm and iso files"), True),
                ("read_details", _("Details of photos, music, video and PDF"),
                 _("Size, duration, author, camera… They can be searched"), True),
                ("thumbnails", _("Thumbnails"),
                 _("The catalog grows about 10 MB per 1,000 pictures"), False),
                ("fingerprints", _("Fingerprints"),
                 _("Finds duplicates by content. Slower: reads a part of every file"), False)):
            row = Adw.SwitchRow(title=title, subtitle=subtitle, active=default)
            self.options[key] = row
            reading.add(row)
        if disk:
            for key, value in (("read_archives", disk.archives), ("read_details", disk.details),
                               ("thumbnails", disk.thumbnails),
                               ("fingerprints", disk.fingerprints)):
                self.options[key].set_active(bool(value))
        page.add(reading)
        self.accept = _form(self, page, _("Update") if disk else _("Scan"), self._on_accept)

        if disk:
            self.name.set_text(disk.name)
        if self.choice is None and current:
            self._add_folder(current)
        elif self.choice:
            self._selected(self.choice)
        self._validate()

    def _add_row(self, volume, selected=False):
        row = Adw.ActionRow(title=GLib.markup_escape_text(volume.name),
                            subtitle=GLib.markup_escape_text(volume.path))
        check = Gtk.CheckButton(valign=Gtk.Align.CENTER, group=self.first_check)
        self.first_check = self.first_check or check
        check.connect("toggled", lambda c: c.get_active() and self._selected(volume))
        row.add_prefix(Gtk.Image(gicon=volume.icon, pixel_size=32))
        row.add_prefix(check)
        row.set_activatable_widget(check)
        self.sources.add(row)
        if selected:
            self.choice = volume
            check.set_active(True)

    def _add_folder(self, path):
        name = os.path.basename(path.rstrip("/")) or path
        self.sources.remove(self.folder_row)
        self._add_row(volumes.Volume(name, path, None, "folder",
                                     Gio.ThemedIcon.new("folder"), None), selected=True)
        self.sources.add(self.folder_row)

    def _choose_folder(self, *_args):
        def chosen(dialog, result):
            try:
                path = dialog.select_folder_finish(result).get_path()
            except GLib.Error:
                return
            if path:
                self._add_folder(path)
        Gtk.FileDialog(title=_("Choose Folder")).select_folder(self.window, None, chosen)

    def _selected(self, volume):
        self.choice = volume
        if self.eject is None:   # still building the dialog
            return
        self.eject.set_sensitive(volume.mount is not None
                                 and (volume.mount.can_eject() or volume.mount.can_unmount()))
        if not self.eject.get_sensitive():
            self.eject.set_active(False)
        if not self.typed_name:
            self.name.set_text(volume.name)
            self.typed_name = False
        self._validate()

    def _on_name(self, *_args):
        self.typed_name = bool(self.disk) or bool(
            self.name.get_text() and self.choice and self.name.get_text() != self.choice.name)
        self._validate()

    def _validate(self):
        if self.accept:
            self.accept.set_sensitive(
                self.choice is not None and bool(self.name.get_text().strip()))

    def _on_accept(self):
        if not self.accept.get_sensitive():
            return
        self.close()
        self.on_accept(self.choice, self.name.get_text().strip(),
                       {key: row.get_active() for key, row in self.options.items()},
                       self.eject.get_active())


class PropertiesDialog(Adw.Dialog):
    """Details of one entry, or shared category and description of several."""

    def __init__(self, window, nodes, on_saved):
        super().__init__(title=_("Properties"), content_width=480)
        self.window, self.catalog = window, window.catalog
        self.nodes, self.on_saved = nodes, on_saved
        single = nodes[0] if len(nodes) == 1 else None
        self.disk = self.catalog.disk(single.disk_id) if single and single.kind == DISK else None
        page = Adw.PreferencesPage()

        texture = thumbnail_texture(self.catalog, single) if single else None
        if texture:
            picture = Adw.PreferencesGroup()
            picture.add(Gtk.Picture(paintable=texture, can_shrink=False,
                                    halign=Gtk.Align.CENTER, css_classes=["card"],
                                    overflow=Gtk.Overflow.HIDDEN))
            page.add(picture)
        details = Adw.PreferencesGroup()
        self.name = None
        if self.disk:
            self.name = Adw.EntryRow(title=_("Disk name"), text=single.name,
                                     activates_default=True)
            details.add(self.name)
            facts = [
                (_("Contents"), _("%(files)d files, %(dirs)d folders") % {
                    "files": self.disk.files, "dirs": self.disk.dirs}),
                (_("Size"), format_size(single.size)),
                (_("Free space"), format_size(self.disk.free)
                 if self.disk.capacity else ""),
                (_("Scanned from"), self.disk.source), (_("Scanned on"),
                                                        format_date(self.disk.scanned_at))]
        elif single:
            chain = self.catalog.ancestors(single.id)
            facts = [(_("Name"), single.name), (_("Disk"), chain[0][1]),
                     (_("Folder"), "/" + "/".join(n for _i, n in chain[1:-1])),
                     (_("Size"), format_size(single.size)),
                     (_("Modified"), format_date(single.mtime)),
                     (_("Points to"), single.link_target)]
        else:
            details.set_title(ngettext("%d item", "%d items", len(nodes)) % len(nodes))
            facts = []
        if single:
            facts.extend(describe(single.meta))
            facts.append((_("Information"), single.info))
        for title, value in facts:
            if value:
                row = Adw.ActionRow(title=title, subtitle=GLib.markup_escape_text(value),
                                    subtitle_selectable=True, css_classes=["property"])
                details.add(row)
        page.add(details)

        notes = Adw.PreferencesGroup()
        self.categories = [name for _i, name, _n in self.catalog.categories()]
        values = {n.category for n in nodes}
        self.mixed_category = len(values) > 1
        self.old_category = None if self.mixed_category else nodes[0].category
        choices = [_("None"), *self.categories]
        if self.mixed_category:
            choices.insert(0, _("Several values"))
        self.category = Adw.ComboRow(title=_("Category"), model=Gtk.StringList.new(choices))
        if self.old_category:
            self.category.set_selected(1 + self.categories.index(self.old_category))
        self.new_category = Adw.EntryRow(title=_("New category"), activates_default=True)
        texts = {n.description or "" for n in nodes}
        self.mixed_description = len(texts) > 1
        self.old_description = "" if self.mixed_description else texts.pop()
        self.description = Adw.EntryRow(
            title=_("Description (several values)") if self.mixed_description
            else _("Description"), text=self.old_description.replace("\n", " "),
            activates_default=True)
        self.shown_description = self.description.get_text()
        self.recursive = Adw.SwitchRow(
            title=_("Apply to everything inside"),
            subtitle=_("Replaces the category and description of its contents"),
            visible=any(n.kind in CONTAINERS for n in nodes))
        for row in (self.category, self.new_category, self.description, self.recursive):
            notes.add(row)
        page.add(notes)
        _form(self, page, _("Save"), self._save)

    def _changes(self):
        recursive = self.recursive.get_active()
        new = self.new_category.get_text().strip()
        index = self.category.get_selected()
        if self.mixed_category:
            index -= 1
        if new:
            category = new
        elif index < 0:
            category = UNCHANGED
        else:
            category = self.categories[index - 1] if index else None
            # An empty field is only spread to the contents if it was emptied on purpose.
            if category == self.old_category and not self.mixed_category and (
                    not recursive or category is None):
                category = UNCHANGED
        description = self.description.get_text()
        if description == self.shown_description:
            description = (self.old_description if recursive and self.old_description
                           else UNCHANGED)
        return category, description, recursive

    def _save(self):
        try:
            if self.name and self.name.get_text().strip() not in ("", self.disk.name):
                self.catalog.rename_disk(self.disk.id, self.name.get_text())
            category, description, recursive = self._changes()
            self.catalog.annotate([n.id for n in self.nodes], category, description, recursive)
        except Exception as error:
            from .tasks import error_text
            self.window.show_error(error_text(error))
            return
        self.close()
        self.on_saved()


class CategoriesDialog(Adw.Dialog):
    def __init__(self, window, on_changed):
        super().__init__(title=_("Categories"), content_width=420, content_height=480)
        self.window, self.catalog, self.on_changed = window, window.catalog, on_changed
        self.page = Adw.PreferencesPage()
        self.group = None
        self.toasts = Adw.ToastOverlay(child=self.page)
        view = Adw.ToolbarView(content=self.toasts)
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        add = Adw.PreferencesGroup()
        self.entry = Adw.EntryRow(title=_("New category"), show_apply_button=True)
        self.entry.connect("apply", self._add)
        add.add(self.entry)
        self.page.add(add)
        self._fill()

    def _fill(self):
        if self.group:
            self.page.remove(self.group)
        self.group = Adw.PreferencesGroup()
        for category_id, name, used in self.catalog.categories():
            row = Adw.EntryRow(title=ngettext("Used by %d item", "Used by %d items", used) % used,
                               text=name, show_apply_button=True)
            row.connect("apply", self._rename, category_id)
            button = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER,
                                tooltip_text=_("Delete category"), css_classes=["flat"])
            button.connect("clicked", self._delete, category_id, name, used)
            row.add_suffix(button)
            self.group.add(row)
        self.page.add(self.group)

    def _changed(self):
        self._fill()
        self.on_changed()

    def _add(self, entry):
        self.catalog.category(entry.get_text())
        entry.set_text("")
        self._changed()

    def _rename(self, row, category_id):
        try:
            self.catalog.rename_category(category_id, row.get_text())
        except CatalogError as error:
            self.toasts.add_toast(Adw.Toast(title=str(error), use_markup=False))
        self._changed()

    def _delete(self, _button, category_id, name, used):
        def delete():
            self.catalog.delete_category(category_id)
            self._changed()
        if not used:
            delete()
            return
        confirm(self, _("Delete “%s”?") % name,
                ngettext("%d item will be left without a category.",
                         "%d items will be left without a category.", used) % used,
                _("Delete"), delete)


def confirm(parent, heading, body, label, on_accept):
    dialog = Adw.AlertDialog(heading=heading, body=body, close_response="cancel",
                             default_response="cancel")
    dialog.add_response("cancel", _("Cancel"))
    dialog.add_response("accept", label)
    dialog.set_response_appearance("accept", Adw.ResponseAppearance.DESTRUCTIVE)
    dialog.connect("response", lambda _d, response: response == "accept" and on_accept())
    dialog.present(parent)
