# SPDX-License-Identifier: GPL-2.0-or-later
"""Small helpers shared by the core and the interface."""
import locale
import os
import re
import time
import unicodedata


class Cancelled(Exception):
    """The user cancelled a long operation."""


class CatalogError(Exception):
    """An error whose message can be shown to the user."""


def fold(text):
    """Key used for searching: ignores case and accents."""
    if not text:
        return ""
    if text.isascii():
        return text.lower()
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()


def decode_name(raw):
    """Bytes to text. Old disks often carry names that are not UTF-8."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", "replace")


def clean_name(name):
    """Name coming from the file system, made safe to store as UTF-8."""
    try:
        name.encode("utf-8")
        return name
    except UnicodeEncodeError:
        return decode_name(os.fsencode(name))


def natural_key(text):
    """Sort key where 'file2' goes before 'file10'."""
    return [(0, int(p), "") if p.isdecimal() else (1, 0, p)
            for p in re.split(r"(\d+)", fold(text)) if p]


def format_size(size):
    if size is None:
        return ""
    if size < 1000:
        return f"{size} B"
    value = float(size)
    for unit in ("kB", "MB", "GB", "TB", "PB"):
        value /= 1000
        if value < 999.95 or unit == "PB":
            return locale.format_string("%.1f", value) + f" {unit}"


def format_duration(seconds):
    hours, rest = divmod(int(seconds), 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes}:{seconds:02}"


def format_date(mtime):
    if not mtime:
        return ""
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(mtime))
    except (OverflowError, ValueError, OSError):
        return ""
