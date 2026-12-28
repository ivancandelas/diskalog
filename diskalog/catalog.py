# SPDX-License-Identifier: GPL-2.0-or-later
"""The catalog: a SQLite file holding the tree of every scanned disk.

A parent always has a smaller id than its children. Exports and the size
totals rely on that, so nodes must be added through NodeWriter.
"""
import json
import re
import sqlite3
import time
from collections import namedtuple
from contextlib import contextmanager
from pathlib import Path

from .i18n import _
from .util import CatalogError, fold

APPLICATION_ID = 0x47544B32  # "GTK2"
SCHEMA_VERSION = 2

DISK, DIR, FILE, LINK, ARCHIVE, UNREADABLE = (
    "disk", "dir", "file", "link", "archive", "unreadable")
CONTAINERS = (DISK, DIR, ARCHIVE)

SCHEMA = """
CREATE TABLE category (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE node (
    id INTEGER PRIMARY KEY,
    parent_id INTEGER,
    disk_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    size INTEGER NOT NULL DEFAULT 0,
    mtime INTEGER,
    mime TEXT,
    link_target TEXT,
    category_id INTEGER REFERENCES category(id) ON DELETE SET NULL,
    description TEXT,
    info TEXT,
    name_key TEXT NOT NULL,
    text_key TEXT NOT NULL
);
CREATE INDEX node_parent ON node(parent_id);
CREATE INDEX node_disk ON node(disk_id);
CREATE INDEX node_category ON node(category_id) WHERE category_id IS NOT NULL;
CREATE TABLE disk (
    id INTEGER PRIMARY KEY,
    node_id INTEGER NOT NULL,
    media TEXT NOT NULL DEFAULT 'folder',
    source TEXT,
    uuid TEXT,
    capacity INTEGER,
    free INTEGER,
    files INTEGER NOT NULL DEFAULT 0,
    dirs INTEGER NOT NULL DEFAULT 0,
    archives INTEGER NOT NULL DEFAULT 1,
    scanned_at INTEGER
);
CREATE VIRTUAL TABLE node_fts USING fts5(
    name_key, text_key, content='node', content_rowid='id', tokenize='trigram');
CREATE TRIGGER node_ad AFTER DELETE ON node BEGIN
    INSERT INTO node_fts(node_fts, rowid, name_key, text_key)
    VALUES ('delete', old.id, old.name_key, old.text_key);
END;
CREATE TRIGGER node_au AFTER UPDATE OF name_key, text_key ON node BEGIN
    INSERT INTO node_fts(node_fts, rowid, name_key, text_key)
    VALUES ('delete', old.id, old.name_key, old.text_key);
    INSERT INTO node_fts(rowid, name_key, text_key)
    VALUES (new.id, new.name_key, new.text_key);
END;
"""

# What each version added. New catalogs start at version 1 and run all of them too.
MIGRATIONS = {
    2: """
ALTER TABLE node ADD COLUMN meta TEXT;
ALTER TABLE node ADD COLUMN fingerprint TEXT;
ALTER TABLE disk ADD COLUMN details INTEGER NOT NULL DEFAULT 1;
ALTER TABLE disk ADD COLUMN thumbnails INTEGER NOT NULL DEFAULT 0;
ALTER TABLE disk ADD COLUMN fingerprints INTEGER NOT NULL DEFAULT 0;
CREATE TABLE thumbnail (node_id INTEGER PRIMARY KEY, data BLOB NOT NULL);
CREATE INDEX node_fingerprint ON node(size, fingerprint) WHERE fingerprint IS NOT NULL;
""",
}

Node = namedtuple("Node", "id parent_id disk_id kind name size mtime mime "
                          "link_target category_id category description info meta")
Disk = namedtuple("Disk", "id node_id name media source uuid capacity free "
                          "files dirs archives scanned_at details thumbnails fingerprints")

_NODE_SELECT = """SELECT n.id, n.parent_id, n.disk_id, n.kind, n.name, n.size,
    n.mtime, n.mime, n.link_target, n.category_id, c.name, n.description, n.info, n.meta
    FROM node n LEFT JOIN category c ON c.id = n.category_id """
_DISK_SELECT = """SELECT d.id, d.node_id, n.name, d.media, d.source, d.uuid,
    d.capacity, d.free, d.files, d.dirs, d.archives, d.scanned_at,
    d.details, d.thumbnails, d.fingerprints
    FROM disk d JOIN node n ON n.id = d.node_id """
_SUBTREE = """WITH RECURSIVE sub(id) AS (
    SELECT value FROM json_each(?)
    UNION SELECT n.id FROM node n JOIN sub ON n.parent_id = sub.id) """

UNCHANGED = object()


def text_key(description, info, meta=None):
    """Search key of everything written about an entry. meta is a JSON object."""
    parts = [description, info]
    if meta:
        parts.extend(v for v in json.loads(meta).values() if isinstance(v, str))
    return fold("\n".join(t for t in parts if t))


def _regexp(pattern, value):
    return value is not None and re.search(pattern, value) is not None


class Catalog:
    """One connection to a catalog. Each thread must open its own."""

    def __init__(self, path, create=False):
        self.path = Path(path)
        if create:
            if self.path.exists():
                raise CatalogError(_("The file already exists."))
            self.path.parent.mkdir(parents=True, exist_ok=True)
        elif not self.path.is_file():
            raise CatalogError(_("The catalog does not exist: %s") % self.path)
        self.db = None
        try:
            self.db = sqlite3.connect(self.path, isolation_level=None, timeout=15)
            if create:
                self.db.executescript(
                    f"PRAGMA application_id={APPLICATION_ID};"
                    f"PRAGMA user_version=1;BEGIN;{SCHEMA}COMMIT;")
            self._check()
            self._migrate()
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=NORMAL")
            self.db.execute("PRAGMA foreign_keys=ON")
        except sqlite3.DatabaseError as error:
            self.close()
            if "not a database" in str(error):
                raise CatalogError(_("This file is not a Diskalog catalog.")) from error
            raise CatalogError(str(error)) from error
        except CatalogError:
            self.close()
            raise
        self.db.create_function("text_key", 3, text_key, deterministic=True)
        self.db.create_function("regexp", 2, _regexp, deterministic=True)

    def _check(self):
        if self._value("PRAGMA application_id") != APPLICATION_ID:
            raise CatalogError(_("This file is not a Diskalog catalog."))
        if self._value("PRAGMA user_version") > SCHEMA_VERSION:
            raise CatalogError(_("This catalog was made with a newer version of Diskalog."))

    def _migrate(self):
        for version in range(2, SCHEMA_VERSION + 1):
            # Checked again inside the transaction: another process may be ahead.
            if self._value("PRAGMA user_version") >= version:
                continue
            with self.transaction():
                if self._value("PRAGMA user_version") < version:
                    for statement in MIGRATIONS[version].split(";"):
                        self.db.execute(statement)
                    self.db.execute(f"PRAGMA user_version={version}")

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def _value(self, sql, args=()):
        row = self.db.execute(sql, args).fetchone()
        return row[0] if row else None

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    # Reading

    def node(self, node_id):
        row = self.db.execute(_NODE_SELECT + "WHERE n.id = ?", (node_id,)).fetchone()
        return Node._make(row) if row else None

    def children(self, node_id):
        """Children of a node, or every disk when node_id is None."""
        where = "WHERE n.parent_id IS ?"
        return [Node._make(r) for r in self.db.execute(_NODE_SELECT + where, (node_id,))]

    def subdirs(self, node_id):
        """(id, name, kind, has_subdirs) of the folders directly inside a node."""
        return self.db.execute(
            """SELECT n.id, n.name, n.kind, EXISTS(
                   SELECT 1 FROM node s WHERE s.parent_id = n.id
                   AND s.kind IN ('dir', 'archive'))
               FROM node n WHERE n.parent_id IS ?
               AND n.kind IN ('disk', 'dir', 'archive')""", (node_id,)).fetchall()

    def ancestors(self, node_id):
        """(id, name) from the disk down to the node itself."""
        chain = []
        while node_id is not None:
            row = self.db.execute(
                "SELECT parent_id, name FROM node WHERE id = ?", (node_id,)).fetchone()
            if row is None:
                break
            chain.append((node_id, row[1]))
            node_id = row[0]
        return chain[::-1]

    def disks(self):
        return [Disk._make(r) for r in self.db.execute(_DISK_SELECT + "ORDER BY n.name_key")]

    def disk(self, disk_id):
        row = self.db.execute(_DISK_SELECT + "WHERE d.id = ?", (disk_id,)).fetchone()
        return Disk._make(row) if row else None

    def categories(self):
        """(id, name, times used)"""
        rows = self.db.execute(
            """SELECT c.id, c.name, (SELECT count(*) FROM node n WHERE n.category_id = c.id)
               FROM category c""").fetchall()
        return sorted(rows, key=lambda r: fold(r[1]))

    def search(self, text="", mode="contains", field="name", category_id=None,
               disk_id=None, kind=None, case_sensitive=False, limit=5000):
        """Nodes that match every criterion.

        mode: contains, glob or regex. field: name, text (description and
        information) or all. kind: files, dirs or None.
        """
        where, args = [], []
        raw = {"name": ["n.name"],
               "text": ["coalesce(n.description, '')", "coalesce(n.info, '')",
                        "coalesce(n.meta, '')"]}
        raw["all"] = raw["name"] + raw["text"]
        keys = {"name": ["n.name_key"], "text": ["n.text_key"],
                "all": ["n.name_key", "n.text_key"]}

        def any_of(template, columns, value):
            where.append("(" + " OR ".join(template.format(c) for c in columns) + ")")
            args.extend([value] * len(columns))

        if text and mode == "contains":
            fts_columns = {"name": "{name_key}", "text": "{text_key}",
                           "all": "{name_key text_key}"}[field]
            for word in text.split():
                key = fold(word)
                if len(key) >= 3:
                    where.append("n.id IN (SELECT rowid FROM node_fts WHERE node_fts MATCH ?)")
                    args.append(f'{fts_columns} : "' + key.replace('"', '""') + '"')
                elif key:
                    any_of("instr({}, ?)", keys[field], key)
                if case_sensitive:
                    any_of("instr({}, ?)", raw[field], word)
        elif text and mode == "glob":
            if case_sensitive:
                any_of("{} GLOB ?", raw[field], text)
            else:
                any_of("{} GLOB ?", keys[field], fold(text))
        elif text and mode == "regex":
            pattern = text if case_sensitive else "(?i)" + text
            try:
                re.compile(pattern)
            except re.error as error:
                raise CatalogError(_("Invalid regular expression: %s") % error) from error
            any_of("{} REGEXP ?", raw[field], pattern)
        if category_id is not None:
            where.append("n.category_id = ?")
            args.append(category_id)
        if disk_id is not None:
            where.append("n.disk_id = ?")
            args.append(disk_id)
        if kind == "files":
            where.append("n.kind NOT IN ('dir', 'disk')")
        elif kind == "dirs":
            where.append("n.kind IN ('dir', 'disk')")
        if not where:
            return []
        sql = _NODE_SELECT + "WHERE " + " AND ".join(where) + " LIMIT ?"
        return [Node._make(r) for r in self.db.execute(sql, (*args, limit))]

    def walk(self, disk_id=None):
        """(disk name, path, Node) for every entry below the disks, parents first."""
        for disk in self.disks():
            if disk_id not in (None, disk.id):
                continue
            paths = {disk.node_id: ""}
            for row in self.db.execute(
                    _NODE_SELECT + "WHERE n.disk_id = ? ORDER BY n.id", (disk.id,)):
                node = Node._make(row)
                if node.id == disk.node_id:
                    continue
                path = f"{paths.get(node.parent_id, '')}/{node.name}"
                if node.kind in CONTAINERS:
                    paths[node.id] = path
                yield disk.name, path, node

    def thumbnail(self, node_id):
        """JPEG bytes, or None."""
        return self._value("SELECT data FROM thumbnail WHERE node_id = ?", (node_id,))

    def duplicates(self, by="name", between_disks=True, min_size=1, limit=1000):
        """Groups of files that seem to be the same, the most wasteful first.

        by: "name" (same name and size) or "content" (same size and fingerprint,
        only for disks scanned with fingerprints). Returns (groups, are there more).
        """
        key = {"name": "name_key", "content": "fingerprint"}[by]
        rows = self.db.execute(
            f"""SELECT json_group_array(id) FROM node
                WHERE kind IN ('file', 'archive') AND size >= ? AND {key} IS NOT NULL
                GROUP BY size, {key}
                HAVING count(*) > 1 AND (NOT ? OR count(DISTINCT disk_id) > 1)
                ORDER BY size * (count(*) - 1) DESC, min(id) LIMIT ?""",
            (min_size, between_disks, limit + 1)).fetchall()
        groups = [[Node._make(r) for r in self.db.execute(
            _NODE_SELECT + "WHERE n.id IN (SELECT value FROM json_each(?)) ORDER BY n.id",
            (ids,))] for ids, in rows[:limit]]
        return groups, len(rows) > limit

    # Writing

    def unique_disk_name(self, name, disk_id=None):
        name = name.strip() or _("Unnamed disk")
        used = {d.name for d in self.disks() if d.id != disk_id}
        candidate, number = name, 2
        while candidate in used:
            candidate = f"{name} ({number})"
            number += 1
        return candidate

    def category(self, name):
        """Id of a category, created if needed. An empty name means none."""
        name = (name or "").strip()
        if not name:
            return None
        self.db.execute("INSERT OR IGNORE INTO category(name) VALUES (?)", (name,))
        return self._value("SELECT id FROM category WHERE name = ?", (name,))

    def rename_category(self, category_id, name):
        name = name.strip()
        if not name:
            raise CatalogError(_("The category needs a name."))
        try:
            self.db.execute("UPDATE category SET name = ? WHERE id = ?", (name, category_id))
        except sqlite3.IntegrityError as error:
            raise CatalogError(_("There is already a category with that name.")) from error

    def delete_category(self, category_id):
        self.db.execute("DELETE FROM category WHERE id = ?", (category_id,))

    def annotate(self, node_ids, category=UNCHANGED, description=UNCHANGED, recursive=False):
        """Set the category (a name) and/or description, optionally on everything inside."""
        with self.transaction():
            sets, args = [], []
            if category is not UNCHANGED:
                sets.append("category_id = ?")
                args.append(self.category(category))
            if description is not UNCHANGED:
                description = (description or "").strip() or None
                sets.append("description = ?")
                args.append(description)
                sets.append("text_key = text_key(?, info, meta)")
                args.append(description)
            if not sets:
                return
            ids = json.dumps(list(node_ids))
            if recursive:
                sql = _SUBTREE + f"UPDATE node SET {', '.join(sets)} WHERE id IN (SELECT id FROM sub)"
                args.insert(0, ids)
            else:
                sql = (f"UPDATE node SET {', '.join(sets)} "
                       "WHERE id IN (SELECT value FROM json_each(?))")
                args.append(ids)
            self.db.execute(sql, args)

    def rename_disk(self, disk_id, name):
        name = self.unique_disk_name(name, disk_id)
        self.db.execute(
            "UPDATE node SET name = ?, name_key = ? "
            "WHERE id = (SELECT node_id FROM disk WHERE id = ?)", (name, fold(name), disk_id))
        return name

    def delete_disk(self, disk_id):
        with self.transaction():
            self.db.execute("DELETE FROM thumbnail WHERE node_id IN "
                            "(SELECT id FROM node WHERE disk_id = ?)", (disk_id,))
            self.db.execute("DELETE FROM node WHERE disk_id = ?", (disk_id,))
            self.db.execute("DELETE FROM disk WHERE id = ?", (disk_id,))

    def annotations(self, disk_id):
        """path -> (category id, description) of the annotated entries of a disk."""
        found = {}
        for row in self.db.execute(
                """SELECT id, category_id, description FROM node WHERE disk_id = ?
                   AND (category_id IS NOT NULL OR description IS NOT NULL)""",
                (disk_id,)).fetchall():
            path = "/".join(name for _id, name in self.ancestors(row[0])[1:])
            found[path] = (row[1], row[2])
        return found


class NodeWriter:
    """Adds nodes in batches. Use it inside a transaction and call finish()."""

    BATCH = 2000

    def __init__(self, catalog):
        self.catalog = catalog
        self.next_id = (catalog._value("SELECT max(id) FROM node") or 0) + 1
        self.rows = []
        self.dirs = {}    # id -> [parent id, total size, mark as unreadable]
        self.files = 0
        self.archive_dirs = 0

    def new_disk(self, name, disk_id=None, notes=None, **fields):
        """Create a disk, or replace the contents of an existing one.

        notes: category_id, description and info of the disk itself.
        """
        db = self.catalog.db
        name = self.catalog.unique_disk_name(name, disk_id)
        if disk_id is not None:
            db.execute("DELETE FROM node WHERE disk_id = ?", (disk_id,))
            db.execute("DELETE FROM disk WHERE id = ?", (disk_id,))
        else:
            disk_id = (self.catalog._value("SELECT max(id) FROM disk") or 0) + 1
        self.disk_id = disk_id
        self.dirs, self.files, self.archive_dirs = {}, 0, 0
        scanned_at = fields.pop("scanned_at", int(time.time()))
        self.node_id = self.add(None, DISK, name, mtime=scanned_at, **(notes or {}))
        fields.update(id=disk_id, node_id=self.node_id, scanned_at=scanned_at)
        db.execute(f"INSERT INTO disk({', '.join(fields)}) "
                   f"VALUES ({', '.join('?' * len(fields))})", tuple(fields.values()))
        return self.node_id

    def add(self, parent, kind, name, size=0, mtime=None, mime=None, link_target=None,
            category_id=None, description=None, info=None, in_archive=False,
            meta=None, fingerprint=None):
        node_id = self.next_id
        self.next_id += 1
        self.rows.append((
            node_id, parent, self.disk_id, kind, name, size, mtime, mime, link_target,
            category_id, description, info, fold(name),
            text_key(description, info, meta), meta, fingerprint))
        if kind in (DISK, DIR):
            self.dirs[node_id] = [parent, 0, False]
            self.archive_dirs += in_archive
        else:
            if parent in self.dirs:
                self.dirs[parent][1] += size
            if not in_archive:
                self.files += 1
        if len(self.rows) >= self.BATCH:
            self.flush()
        return node_id

    def mark_unreadable(self, node_id):
        self.dirs[node_id][2] = True

    def add_thumbnail(self, data, node_id):
        self.catalog.db.execute("INSERT INTO thumbnail VALUES (?, ?)", (node_id, data))

    def move_thumbnail(self, old_id, node_id):
        self.catalog.db.execute(
            "UPDATE thumbnail SET node_id = ? WHERE node_id = ?", (node_id, old_id))

    def flush(self):
        self.catalog.db.executemany(
            f"INSERT INTO node VALUES ({', '.join('?' * 16)})", self.rows)
        self.rows.clear()

    def finish_disk(self):
        """Write the search index, folder totals and counters of the current disk."""
        self.flush()
        for node_id in sorted(self.dirs, reverse=True):
            parent, size, _bad = self.dirs[node_id]
            if parent in self.dirs:
                self.dirs[parent][1] += size
        db = self.catalog.db
        # Left over from the previous contents of an updated disk.
        db.execute("DELETE FROM thumbnail WHERE node_id NOT IN (SELECT id FROM node)")
        # Indexing a whole disk at once is far faster than a trigger on each insert.
        db.execute("INSERT INTO node_fts(rowid, name_key, text_key) "
                   "SELECT id, name_key, text_key FROM node WHERE disk_id = ?", (self.disk_id,))
        db.executemany("UPDATE node SET size = ? WHERE id = ?",
                       ((d[1], i) for i, d in self.dirs.items() if d[1]))
        db.executemany("UPDATE node SET kind = 'unreadable' WHERE id = ?",
                       ((i,) for i, d in self.dirs.items() if d[2]))
        db.execute("UPDATE disk SET files = ?, dirs = ? WHERE id = ?",
                   (self.files, len(self.dirs) - 1 - self.archive_dirs, self.disk_id))
