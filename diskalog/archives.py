# SPDX-License-Identifier: GPL-2.0-or-later
"""List what is inside archives, packages and disk images, without extracting."""
import tarfile
import time
import zipfile

from . import libarchive
from .util import clean_name

ZIP_SUFFIXES = (".zip", ".jar", ".cbz", ".epub", ".apk", ".whl")
TAR_SUFFIXES = (".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tbz", ".tar.xz", ".txz")
OTHER_SUFFIXES = (".rpm", ".deb", ".iso", ".7z", ".rar", ".cbr", ".cab", ".cpio", ".tar.zst",
                  ".tzst", ".tar.lz4")
MAX_ENTRIES = 100_000


def is_archive(name):
    name = name.lower()
    return name.endswith(ZIP_SUFFIXES + TAR_SUFFIXES) or (
        name.endswith(OTHER_SUFFIXES) and libarchive.available())


def _zip_entries(path):
    with zipfile.ZipFile(path) as archive:
        for info in archive.infolist():
            try:
                mtime = int(time.mktime((*info.date_time, 0, 0, -1)))
            except (OverflowError, ValueError):
                mtime = None
            yield info.filename, info.is_dir(), info.file_size, mtime


def _tar_entries(path):
    # Stream mode: members are not kept in memory for random access.
    with tarfile.open(path, "r|*") as archive:
        for info in archive:
            archive.members = []
            yield info.name, info.isdir(), info.size, int(info.mtime)


def _deb_entries(path):
    """A .deb is an "ar" file; the installed files are in its data.tar member."""
    with open(path, "rb") as f:
        if f.read(8) != b"!<arch>\n":
            raise ValueError("not a deb package")
        while len(header := f.read(60)) == 60:
            size = int(header[48:58])
            if header[:16].startswith(b"data.tar"):
                part = f.tell(), size
                break
            f.seek(size + size % 2, 1)
        else:
            raise ValueError("no data in the package")
    return libarchive.entries(path, part)


def _reader(path):
    lower = path.lower()
    if lower.endswith(ZIP_SUFFIXES):
        return _zip_entries(path)
    if lower.endswith(TAR_SUFFIXES):
        return _tar_entries(path)
    if lower.endswith(".deb"):
        return _deb_entries(path)
    return libarchive.entries(path)


def entries(path):
    """Yield (path parts, is_dir, size, mtime) of each entry, up to MAX_ENTRIES."""
    for count, (name, is_dir, size, mtime) in enumerate(_reader(path)):
        if count >= MAX_ENTRIES:
            return
        parts = [p for p in clean_name(name).split("/") if p not in ("", ".", "..")]
        if parts:
            yield parts, is_dir, size, mtime
