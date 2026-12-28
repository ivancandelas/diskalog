# SPDX-License-Identifier: GPL-2.0-or-later
"""Show to people the details stored by probe.py."""
import json

from .i18n import _
from .util import format_duration


def describe(meta):
    """List of (label, text) from the JSON stored in a node."""
    if not meta:
        return []
    found = json.loads(meta)
    rows = []
    if found.get("width") and found.get("height"):
        rows.append((_("Dimensions"), f"{found['width']} × {found['height']}"))
    if found.get("duration"):
        rows.append((_("Duration"), format_duration(found["duration"])))
    for key, label in (("title", _("Title")), ("artist", _("Author")), ("album", _("Album")),
                       ("year", _("Year")), ("genre", _("Genre")), ("taken", _("Taken on")),
                       ("camera", _("Camera")), ("codec", _("Video format")),
                       ("pages", _("Pages"))):
        if found.get(key):
            rows.append((label, str(found[key])))
    return rows


def summary(node):
    """Everything known of an entry in one line, for the exports."""
    parts = [node.info] if node.info else []
    parts.extend(f"{label}: {text}" for label, text in describe(node.meta))
    return " · ".join(parts)
