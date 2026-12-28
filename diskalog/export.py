# SPDX-License-Identifier: GPL-2.0-or-later
"""Export the catalog to CSV or to a self-contained HTML page."""
import csv
import os
from contextlib import contextmanager
from html import escape

from .details import summary
from .i18n import _
from .util import Cancelled, CatalogError, format_date, format_size


@contextmanager
def _replacing(path, **kwargs):
    """Write to a temporary file, so a failed export never damages an existing one."""
    part = f"{path}.part"
    try:
        with open(part, "w", **kwargs) as f:
            yield f
        os.replace(part, path)
    except BaseException as error:
        if os.path.exists(part):
            os.unlink(part)
        if isinstance(error, OSError):
            raise CatalogError(_("The file could not be written: %s") % error.strerror) from error
        raise


def _walk(catalog, disk_id, progress, cancelled):
    for count, item in enumerate(catalog.walk(disk_id)):
        if count % 500 == 0:
            if cancelled and cancelled():
                raise Cancelled
            if progress:
                progress(count, item[1])
        yield item


def to_csv(catalog, path, disk_id=None, progress=None, cancelled=None):
    # The BOM makes spreadsheets read accents correctly.
    with _replacing(path, encoding="utf-8-sig", newline="") as f:
        out = csv.writer(f)
        out.writerow([_("Disk"), _("Path"), _("Kind"), _("Size"), _("Modified"), _("Category"),
                      _("Description"), _("Information")])
        for disk, node_path, n in _walk(catalog, disk_id, progress, cancelled):
            out.writerow([disk, node_path, n.kind, n.size, format_date(n.mtime),
                          n.category or "", n.description or "", summary(n)])


_STYLE = """:root{color-scheme:light dark}body{font:15px/1.45 system-ui,sans-serif;margin:2rem auto;
max-width:75rem;padding:0 1rem}table{border-collapse:collapse;width:100%}th,td{text-align:left;
padding:.3rem .6rem;border-bottom:1px solid #8884;vertical-align:top;overflow-wrap:anywhere}
td.n{white-space:nowrap;text-align:right}th{position:sticky;top:0;background:Canvas}"""


def to_html(catalog, path, disk_id=None, progress=None, cancelled=None):
    title = escape(catalog.path.stem)
    disks = {d.name: d for d in catalog.disks()}
    with _replacing(path, encoding="utf-8") as f:
        f.write(f'<!DOCTYPE html>\n<html><head><meta charset="utf-8"><title>{title}</title>'
                f'<meta name="viewport" content="width=device-width"><style>{_STYLE}</style>'
                f"</head><body><h1>{title}</h1>\n")
        current = None
        for disk, node_path, n in _walk(catalog, disk_id, progress, cancelled):
            if disk != current:
                if current is not None:
                    f.write("</table>\n")
                current = disk
                root = catalog.node(disks[disk].node_id)
                f.write(f"<h2>{escape(disk)}</h2><p>{format_size(root.size)}"
                        f" · {escape(root.description or '')}</p>\n<table><tr>")
                for head in (_("Path"), _("Size"), _("Modified"), _("Category"),
                             _("Description")):
                    f.write(f"<th>{escape(head)}</th>")
                f.write("</tr>\n")
            slash = "/" if n.kind == "dir" else ""
            f.write(f'<tr><td>{escape(node_path)}{slash}</td><td class="n">{format_size(n.size)}'
                    f'</td><td class="n">{format_date(n.mtime)}</td>'
                    f"<td>{escape(n.category or '')}</td>"
                    f"<td>{escape(n.description or '')}</td></tr>\n")
        if current is not None:
            f.write("</table>\n")
        f.write("</body></html>\n")
