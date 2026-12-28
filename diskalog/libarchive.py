# SPDX-License-Identifier: GPL-2.0-or-later
"""Minimal reader on top of the libarchive C library, only to list entries."""
import ctypes
import ctypes.util

from .util import decode_name

_EOF, _WARN = 1, -20
_DIRECTORY = 0o040000
_lib = None
_READ = ctypes.CFUNCTYPE(ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.POINTER(ctypes.c_void_p))


def _load():
    global _lib
    if _lib is None:
        _lib = False
        for name in ("libarchive.so.13", ctypes.util.find_library("archive")):
            try:
                lib = ctypes.CDLL(name) if name else None
            except OSError:
                continue
            if lib:
                pointer, text, number = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int
                for function, result, arguments in (
                        ("archive_read_new", pointer, []),
                        ("archive_read_support_filter_all", number, [pointer]),
                        ("archive_read_support_format_all", number, [pointer]),
                        ("archive_read_open_fd", number, [pointer, number, ctypes.c_size_t]),
                        ("archive_read_open", number,
                         [pointer, pointer, pointer, _READ, pointer]),
                        ("archive_read_next_header", number,
                         [pointer, ctypes.POINTER(pointer)]),
                        ("archive_read_free", number, [pointer]),
                        ("archive_error_string", text, [pointer]),
                        ("archive_entry_pathname_utf8", text, [pointer]),
                        ("archive_entry_pathname", text, [pointer]),
                        ("archive_entry_filetype", ctypes.c_uint, [pointer]),
                        ("archive_entry_size", ctypes.c_int64, [pointer]),
                        ("archive_entry_mtime_is_set", number, [pointer]),
                        ("archive_entry_mtime", ctypes.c_long, [pointer])):
                    getattr(lib, function).restype = result
                    getattr(lib, function).argtypes = arguments
                _lib = lib
                break
    return _lib


def available():
    return bool(_load())


def _part_reader(f, offset, size):
    """Callback that gives libarchive only one part of a file."""
    f.seek(offset)
    state = {"left": size, "data": None}

    @_READ
    def read(_archive, _data, buffer):
        try:
            data = f.read(min(state["left"], 1 << 16))
        except OSError:
            return -1
        state["left"] -= len(data)
        state["data"] = ctypes.create_string_buffer(data, max(len(data), 1))   # kept alive
        buffer[0] = ctypes.addressof(state["data"])
        return len(data)
    return read


def entries(path, part=None):
    """Yield (name, is_dir, size, mtime). part: (offset, size) to read only that."""
    lib = _load()
    with open(path, "rb", buffering=0) as f:
        archive = lib.archive_read_new()
        try:
            lib.archive_read_support_filter_all(archive)
            lib.archive_read_support_format_all(archive)
            entry = ctypes.c_void_p()
            if part:
                callback = _part_reader(f, *part)
                status = lib.archive_read_open(archive, None, None, callback, None)
            else:
                status = lib.archive_read_open_fd(archive, f.fileno(), 1 << 16)
            while status >= _WARN:
                status = lib.archive_read_next_header(archive, ctypes.byref(entry))
                if status == _EOF:
                    return
                if status < _WARN:
                    break
                name = lib.archive_entry_pathname_utf8(entry) or lib.archive_entry_pathname(entry)
                if name:
                    mtime = (lib.archive_entry_mtime(entry)
                             if lib.archive_entry_mtime_is_set(entry) else None)
                    yield (decode_name(name), lib.archive_entry_filetype(entry) == _DIRECTORY,
                           lib.archive_entry_size(entry), mtime)
            message = lib.archive_error_string(archive)
            raise OSError((message or b"unreadable archive").decode("utf-8", "replace"))
        finally:
            lib.archive_read_free(archive)
