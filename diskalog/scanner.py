# SPDX-License-Identifier: GPL-2.0-or-later
"""Read a folder or mounted disk into the catalog."""
import hashlib
import json
import mimetypes
import os
import shutil
import stat
from dataclasses import dataclass
from functools import partial

from . import archives
from .catalog import ARCHIVE, DIR, FILE, LINK, UNREADABLE, NodeWriter
from .i18n import _
from .probe import Prober, supported
from .util import Cancelled, CatalogError, clean_name


@dataclass
class ScanResult:
    disk_id: int
    node_id: int
    files: int = 0
    dirs: int = 0
    errors: int = 0
    lost_annotations: int = 0


def nested_mounts():
    """Mount points of the system, to avoid entering other disks while scanning."""
    try:
        with open("/proc/self/mountinfo", encoding="utf-8", errors="surrogateescape") as f:
            points = (line.split(" ")[4] for line in f)
            return {p.replace("\\040", " ").replace("\\011", "\t")
                    .replace("\\012", "\n").replace("\\134", "\\") for p in points}
    except OSError:
        return set()


FINGERPRINT_CHUNK = 256 * 1024


def fingerprint(path, size):
    """Hash of the start, middle and end of a file (all of it if it is small).

    Reading whole disks would take hours. Two files with the same size and
    fingerprint are almost certainly equal, but it is not a proof.
    """
    digest = hashlib.blake2b(digest_size=16)
    with open(path, "rb") as f:
        if size <= FINGERPRINT_CHUNK * 3:
            while data := f.read(FINGERPRINT_CHUNK):
                digest.update(data)
        else:
            for offset in (0, (size - FINGERPRINT_CHUNK) // 2, size - FINGERPRINT_CHUNK):
                f.seek(offset)
                digest.update(f.read(FINGERPRINT_CHUNK))
    return digest.hexdigest()


def _known_files(catalog, disk_id):
    """path -> what was already learned of each file, to avoid reading it again."""
    rows = catalog.db.execute(
        """SELECT n.id, n.size, n.mtime, n.meta, n.fingerprint, t.node_id IS NOT NULL
           FROM node n LEFT JOIN thumbnail t ON t.node_id = n.id WHERE n.disk_id = ?
           AND (n.meta IS NOT NULL OR n.fingerprint IS NOT NULL OR t.node_id IS NOT NULL)""",
        (disk_id,)).fetchall()
    return {"/".join(n for _i, n in catalog.ancestors(row[0])[1:]): row for row in rows}


def _guess_mime(name):
    mime, encoding = mimetypes.guess_type(name, strict=False)
    if encoding:
        return {"gzip": "application/gzip", "bzip2": "application/x-bzip2",
                "xz": "application/x-xz"}.get(encoding, "application/octet-stream")
    return mime


def scan(catalog, root, name, *, media="folder", uuid=None, read_archives=True,
         read_details=True, thumbnails=False, fingerprints=False, disk_id=None, progress=None, cancelled=None):
    """Scan root as a disk called name.

    With disk_id, that disk is replaced and its categories and descriptions are
    carried over by path. Nothing is written if it fails or is cancelled.
    progress(count, path) and cancelled() are called often.
    """
    root = os.path.realpath(root)
    try:
        root_dev = os.stat(root).st_dev
        os.scandir(root).close()
        usage = shutil.disk_usage(root)
    except OSError as error:
        raise CatalogError(_("The folder cannot be read: %s") % error.strerror) from error

    def check(count=0, path=None):
        if cancelled and cancelled():
            raise Cancelled
        if progress and path is not None:
            progress(count, path)

    with catalog.transaction(), Prober(read_details, thumbnails) as prober:
        old = catalog.annotations(disk_id) if disk_id is not None else {}
        old_disk = catalog.disk(disk_id) if disk_id is not None else None
        known = _known_files(catalog, disk_id) if disk_id is not None else {}
        carried = set()

        def notes(rel):
            if rel in old:
                carried.add(rel)
                return {"category_id": old[rel][0], "description": old[rel][1]}
            return {}

        writer = NodeWriter(catalog)
        node_id = writer.new_disk(
            name, disk_id, notes(""), media=media, source=clean_name(root), uuid=uuid,
            capacity=usage.total, free=usage.free, archives=int(read_archives),
            details=int(read_details), thumbnails=int(thumbnails),
            fingerprints=int(fingerprints))
        errors = 0

        def learn(path, rel, size, mtime, mime):
            """(fields for the node, function that stores its thumbnail or None)"""
            old_id, old_size, old_mtime, meta, digest, has_thumb = known.get(rel, [None] * 6)
            if (old_size, old_mtime) != (size, mtime):
                meta = digest = has_thumb = None
            fields, store = {}, None
            if fingerprints and size:
                if digest is None:
                    try:
                        digest = fingerprint(path, size)
                    except OSError:
                        pass   # counted as readable: its entry is still useful
                fields["fingerprint"] = digest
            if (read_details or thumbnails) and size and supported(mime):
                want_thumb = thumbnails and not mime.startswith("audio/")
                if (meta or not read_details) and (has_thumb or not want_thumb):
                    data = None
                else:
                    found, data = prober.probe(path, mime, check)
                    meta = json.dumps(found, ensure_ascii=False) if found else None
                if read_details:
                    fields["meta"] = meta
                if thumbnails and data:
                    store = partial(writer.add_thumbnail, data)
                elif thumbnails and has_thumb:
                    store = partial(writer.move_thumbnail, old_id)
            return fields, store

        mounts = nested_mounts() - {root}
        pending = [(root, "", node_id)]
        while pending:
            folder, rel_folder, parent = pending.pop()
            check(writer.files, folder)
            try:
                with os.scandir(folder) as it:
                    found = list(it)
            except OSError:
                errors += 1
                if parent != node_id:
                    writer.mark_unreadable(parent)
                continue
            for entry in found:
                check()
                entry_name = clean_name(entry.name)
                rel = f"{rel_folder}/{entry_name}" if rel_folder else entry_name
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    errors += 1
                    writer.add(parent, UNREADABLE, entry_name, **notes(rel))
                    continue
                mtime = int(st.st_mtime)
                if stat.S_ISDIR(st.st_mode):
                    child = writer.add(parent, DIR, entry_name, mtime=mtime, **notes(rel))
                    if entry.path not in mounts:
                        pending.append((entry.path, rel, child))
                elif stat.S_ISLNK(st.st_mode):
                    try:
                        target = clean_name(os.readlink(entry.path))
                    except OSError:
                        target = None
                    writer.add(parent, LINK, entry_name, mtime=mtime, link_target=target,
                               **notes(rel))
                elif (read_archives and stat.S_ISREG(st.st_mode)
                      and archives.is_archive(entry.name)):
                    check(writer.files, entry.path)
                    mime = _guess_mime(entry_name)
                    fields, _store = learn(entry.path, rel, st.st_size, mtime, mime)
                    child = writer.add(parent, ARCHIVE, entry_name, st.st_size, mtime, mime,
                                       **fields, **notes(rel))
                    try:
                        _add_archive(writer, child, entry.path, rel, notes, check)
                    except Cancelled:
                        raise
                    except Exception:  # damaged archives fail in many different ways
                        errors += 1
                else:
                    size = st.st_size if stat.S_ISREG(st.st_mode) else 0
                    mime = _guess_mime(entry_name)
                    if size and (fingerprints or supported(mime)):
                        check(writer.files, entry.path)
                    fields, store = learn(entry.path, rel, size, mtime, mime)
                    child = writer.add(parent, FILE, entry_name, size, mtime, mime,
                                       **fields, **notes(rel))
                    if store:
                        store(child)

        # An unplugged disk looks like an empty or half-empty folder.
        try:
            gone = os.stat(root).st_dev != root_dev
        except OSError:
            gone = True
        if gone:
            raise CatalogError(_("The disk was disconnected during the scan."))
        if old_disk and old_disk.files + old_disk.dirs and writer.next_id == node_id + 1:
            raise CatalogError(_("The folder is empty. Is the disk mounted?"))

        writer.finish_disk()
        disk = catalog.disk(writer.disk_id)
        return ScanResult(disk.id, node_id, disk.files, disk.dirs, errors,
                          len(old) - len(carried))


def _add_archive(writer, archive_id, path, rel, notes, check):
    """Add the contents of an archive."""
    folders = {(): archive_id}

    def folder(parts, mtime=None):
        if parts not in folders:
            parent = folder(parts[:-1])
            folders[parts] = writer.add(parent, DIR, parts[-1], mtime=mtime, in_archive=True,
                                        **notes("/".join((rel, *parts))))
        return folders[parts]

    for parts, is_dir, size, mtime in archives.entries(path):
        check()
        parts = tuple(parts[:200])
        if is_dir:
            folder(parts, mtime)
        else:
            writer.add(folder(parts[:-1]), FILE, parts[-1], size, mtime,
                       _guess_mime(parts[-1]), in_archive=True,
                       **notes("/".join((rel, *parts))))
