# SPDX-License-Identifier: GPL-2.0-or-later
"""Import catalogs of the original GTKtalog: formats 4.0 (0.10.1 to 1.0.4) and 3.

Layout: length-prefixed format name, then a gzip stream with a mask, the
descriptions, the categories and the tree. The tree is a series of marks: a node
(0), go down (2), go up (1) and end (99). Archives (VFS) hold a nested tree,
closed by its own end mark, whose nodes only have a name and a type. Format 3 has
no masks: every field is always present, and it may not be compressed.
"""
import gzip
import struct
import zlib

from .catalog import ARCHIVE, DIR, FILE, LINK, UNREADABLE, NodeWriter
from .i18n import _
from .util import Cancelled, CatalogError, decode_name

FORMATS = {b"gtktalog 4.0": 4, b"gtktalog 3gz": 3, b"gtktalog 3": 3}
UP, DOWN, NODE, END = 1, 2, 0, 99
T_LINK_DEST, T_DISK, T_DIR, T_FILE, T_LINK, T_VFS, T_VFS_EXT, T_UNREADABLE, T_CD = range(9)
MAX_STRING = 16 * 1024 * 1024


class _Reader:
    def __init__(self, stream):
        self.stream = stream

    def read(self, size):
        data = self.stream.read(size)
        if len(data) != size:
            raise EOFError
        return data

    def u8(self):
        return self.read(1)[0]

    def u16(self):
        return struct.unpack("<H", self.read(2))[0]

    def u32(self):
        return struct.unpack("<I", self.read(4))[0]

    def string(self):
        size = self.u32()
        if size > MAX_STRING:
            raise ValueError("string too long")
        return decode_name(self.read(size)) if size else ""

    def strings(self):
        return [self.string() for _i in range(self.u32())]


def _open(path):
    """(format version, file placed after the header)"""
    f = open(path, "rb")
    start = f.read(16)
    size = int.from_bytes(start[:4], "little")
    if start[4:4 + size] in FORMATS and size <= 12:
        f.seek(4 + size)
        return FORMATS[start[4:4 + size]], f
    f.close()
    if start.startswith((b"gtktalog", b"Catalog 2")):
        raise CatalogError(_("This catalog comes from a very old GTKtalog and its format is "
                             "not supported. Open it and save it with GTKtalog 0.10 first."))
    raise CatalogError(_("This file is not a catalog of the original GTKtalog."))


def import_catalog(catalog, path, progress=None, cancelled=None):
    """Add every disk of an old catalog. Returns the number of disks added."""
    try:
        version, f = _open(path)
    except OSError as error:
        raise CatalogError(str(error)) from error
    with f, catalog.transaction():
        try:
            compressed = f.read(2) == b"\x1f\x8b"
            f.seek(-2, 1)
            stream = gzip.GzipFile(fileobj=f) if compressed else f
            return _import(catalog, version, _Reader(stream), progress, cancelled)
        except (EOFError, OSError, ValueError, IndexError, zlib.error, struct.error) as error:
            raise CatalogError(_("The catalog is damaged and was not imported.")) from error


def _import(catalog, version, reader, progress, cancelled):
    mask = reader.u16() if version == 4 else 3
    descriptions = reader.strings() if mask & 1 else []
    names = reader.strings() if mask & 2 else []
    categories = [catalog.category(n) for n in names]
    writer = NodeWriter(catalog)
    disks = count = 0

    def pick(items, number):
        return items[number - 1] or None if 0 < number <= len(items) else None

    # Depth 0 holds the disks. Each level of the stack is the parent for that depth.
    stack, last, vfs_floor = [], None, None

    def finish_disk():
        if disks:
            writer.finish_disk()

    while True:
        mark = reader.u8()
        if mark == END:
            if vfs_floor is None:
                break
            del stack[vfs_floor:]
            vfs_floor = None
        elif mark == DOWN:
            stack.append(last)
        elif mark == UP:
            last = stack.pop()
        elif mark == NODE:
            count += 1
            if count % 500 == 0:
                if cancelled and cancelled():
                    raise Cancelled
                if progress:
                    progress(count, "")
            name = reader.string() or _("unnamed")
            parent = stack[-1]
            if vfs_floor is not None:
                kind = reader.u32()
                if kind == T_LINK_DEST:
                    _set_target(writer, parent, name)
                    continue
                node_kind = {T_FILE: FILE, T_LINK: LINK, T_UNREADABLE: UNREADABLE}.get(kind, DIR)
                last = writer.add(parent, node_kind, name, in_archive=True)
                continue
            size = reader.u32()
            kind = reader.u16() if version == 4 else reader.u32()
            mtime = reader.u32()
            fields = reader.u16() if version == 4 else 7
            category = pick(categories, reader.u16()) if fields & 1 else None
            description = pick(descriptions, reader.u16()) if fields & 2 else None
            info = reader.string() or None if fields & 4 else None
            mime = reader.string() or None if fields & 8 else None
            if mime and "/" not in mime:
                mime = None
            if kind == T_LINK_DEST:
                _set_target(writer, parent, name)
                continue
            if parent is None:
                finish_disk()
                source = info if kind == T_DISK and info and info.startswith("/") else None
                notes = {"category_id": category, "description": description,
                         "info": None if source else info}
                last = writer.new_disk(name, notes=notes, source=source,
                                       media="optical" if kind == T_CD else "drive",
                                       **({"scanned_at": mtime} if mtime else {}))
                disks += 1
                continue
            node_kind = {T_FILE: FILE, T_LINK: LINK, T_UNREADABLE: UNREADABLE, T_VFS: ARCHIVE,
                         T_VFS_EXT: ARCHIVE}.get(kind, DIR)
            last = writer.add(parent, node_kind, name, 0 if node_kind == DIR else size,
                              mtime or None, mime, category_id=category,
                              description=description, info=info)
            if kind == T_VFS:
                vfs_floor = len(stack)
        else:
            raise ValueError(f"unknown mark {mark}")
    finish_disk()
    return disks


def _set_target(writer, link_id, target):
    """In the old format the target of a link is a child node of the link."""
    if writer.rows and writer.rows[-1][0] == link_id:
        row = list(writer.rows[-1])
        row[8] = target
        writer.rows[-1] = tuple(row)
    else:
        writer.catalog.db.execute(
            "UPDATE node SET link_target = ? WHERE id = ?", (target, link_id))
