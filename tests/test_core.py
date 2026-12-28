# SPDX-License-Identifier: GPL-2.0-or-later
import csv
import gzip
import io
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import tarfile
import tempfile
import unittest
import wave
import zipfile
from pathlib import Path
from unittest import mock

from diskalog import catalog, details, export, legacy, probe, scanner
from diskalog.catalog import Catalog
from diskalog.util import Cancelled, CatalogError, format_size, natural_key

DATA = Path(__file__).parent / "data"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.cat = Catalog(self.tmp / "c.diskalog", create=True)
        self.addCleanup(self.cat.close)

    def make_disk(self):
        root = self.tmp / "disk"
        (root / "Música/Rock").mkdir(parents=True)
        (root / "empty").mkdir()
        (root / "Música/Rock/Canción 1.mp3").write_bytes(b"x" * 1000)
        (root / "Música/notas.txt").write_bytes(b"y" * 50)
        (root / "LEEME.TXT").write_bytes(b"z" * 7)
        (root / "link").symlink_to("LEEME.TXT")
        with zipfile.ZipFile(root / "fotos.zip", "w") as z:
            z.writestr("viaje/playa.jpg", b"1" * 300)
            z.writestr("../fuera.txt", b"2")
        with tarfile.open(root / "src.tar.gz", "w:gz") as t:
            info = tarfile.TarInfo("src/main.c")
            info.size = 20
            t.addfile(info, io.BytesIO(b"3" * 20))
        (root / "bad.zip").write_bytes(b"not a zip")
        return root

    def paths(self, disk_id=None):
        return {p: n for _d, p, n in self.cat.walk(disk_id)}

    def names(self, *args, **kwargs):
        return sorted(n.name for n in self.cat.search(*args, **kwargs))

    def check_fts(self):
        self.cat.db.execute("INSERT INTO node_fts(node_fts, rank) VALUES ('integrity-check', 1)")


class ScanTest(Base):
    def test_scan(self):
        root = self.make_disk()
        result = scanner.scan(self.cat, root, "Uno")
        paths = self.paths()
        self.assertEqual((result.files, result.dirs, result.errors), (7, 3, 1))
        self.assertEqual(paths["/Música"].size, 1050)
        self.assertEqual(paths["/link"].link_target, "LEEME.TXT")
        self.assertEqual(paths["/fotos.zip/viaje/playa.jpg"].size, 300)
        self.assertIn("/fotos.zip/fuera.txt", paths)
        self.assertEqual(paths["/src.tar.gz/src/main.c"].size, 20)
        self.assertEqual(paths["/bad.zip"].kind, "archive")
        total = sum(p.lstat().st_size for p in root.rglob("*")
                    if p.is_file() and not p.is_symlink())
        self.assertEqual(self.cat.node(result.node_id).size, total)
        self.check_fts()

    def test_without_archives(self):
        scanner.scan(self.cat, self.make_disk(), "Uno", read_archives=False)
        self.assertNotIn("/fotos.zip/viaje", self.paths())

    def test_non_utf8_names(self):
        root = self.tmp / "old"
        root.mkdir()
        os.close(os.open(os.fsencode(root) + b"/ni\xf1o.txt", os.O_CREAT | os.O_WRONLY))
        scanner.scan(self.cat, root, "Viejo")
        self.assertIn("/niño.txt", self.paths())

    def test_cancel_and_failures_leave_no_trace(self):
        root = self.make_disk()
        with self.assertRaises(Cancelled):
            scanner.scan(self.cat, root, "Uno", cancelled=lambda: True)
        with self.assertRaises(CatalogError):
            scanner.scan(self.cat, self.tmp / "missing", "Uno")
        self.assertEqual(self.cat.disks(), [])

    @unittest.skipIf(os.getuid() == 0, "root can read everything")
    def test_unreadable_folder(self):
        root = self.make_disk()
        (root / "empty").chmod(0)
        self.addCleanup((root / "empty").chmod, 0o700)
        self.assertEqual(scanner.scan(self.cat, root, "Uno").errors, 2)
        self.assertEqual(self.paths()["/empty"].kind, "unreadable")

    def test_update_keeps_notes(self):
        root = self.make_disk()
        first = scanner.scan(self.cat, root, "Uno")
        other = scanner.scan(self.cat, root, "Otro")
        paths = self.paths(first.disk_id)
        self.cat.annotate([paths["/Música/notas.txt"].id], "Letras", "acordes")
        self.cat.annotate([first.node_id], description="mi disco")
        self.cat.annotate([paths["/LEEME.TXT"].id], "Letras")
        self.cat.annotate([paths["/fotos.zip/viaje/playa.jpg"].id], description="mar")
        (root / "LEEME.TXT").unlink()
        (root / "nuevo.txt").write_text("n")
        result = scanner.scan(self.cat, root, "Uno", disk_id=first.disk_id)
        paths = self.paths(first.disk_id)
        self.assertEqual(result.disk_id, first.disk_id)
        self.assertEqual(result.lost_annotations, 1)
        self.assertIn("/nuevo.txt", paths)
        self.assertEqual(paths["/Música/notas.txt"].category, "Letras")
        self.assertEqual(paths["/fotos.zip/viaje/playa.jpg"].description, "mar")
        self.assertEqual(self.cat.node(result.node_id).description, "mi disco")
        self.assertEqual([d.name for d in self.cat.disks()], ["Otro", "Uno"])
        self.assertEqual(len(self.paths(other.disk_id)), len(paths))
        self.check_fts()

    def test_update_refuses_empty_folder(self):
        root = self.make_disk()
        first = scanner.scan(self.cat, root, "Uno")
        shutil.rmtree(root)
        root.mkdir()
        with self.assertRaises(CatalogError):
            scanner.scan(self.cat, root, "Uno", disk_id=first.disk_id)
        self.assertIn("/LEEME.TXT", self.paths())


class CatalogTest(Base):
    def setUp(self):
        super().setUp()
        self.disk = scanner.scan(self.cat, self.make_disk(), "Uno")

    def test_search(self):
        self.assertEqual(self.names("cancion"), ["Canción 1.mp3"])
        self.assertEqual(self.names("1 CANCIÓN"), ["Canción 1.mp3"])
        self.assertEqual(self.names("ca"), ["Canción 1.mp3", "Música"])
        self.assertEqual(self.names("cancion", case_sensitive=True), [])
        self.assertEqual(self.names("*.txt", mode="glob"), ["LEEME.TXT", "fuera.txt", "notas.txt"])
        self.assertEqual(self.names("*.TXT", mode="glob", case_sensitive=True), ["LEEME.TXT"])
        self.assertEqual(self.names(r"^\w+\.jpg$", mode="regex"), ["playa.jpg"])
        self.assertEqual(self.names('a"b* OR'), [])
        self.assertEqual(self.names("rock", kind="files"), [])
        self.assertEqual(self.names("rock", kind="dirs"), ["Rock"])
        self.assertEqual(self.names("rock", disk_id=99), [])
        self.assertEqual(self.names(), [])
        with self.assertRaises(CatalogError):
            self.names("(", mode="regex")

    def test_annotate(self):
        folder = self.paths()["/Música"].id
        self.cat.annotate([folder], "Música", "Colección de papá", recursive=True)
        inside = ["Canción 1.mp3", "Música", "Rock", "notas.txt"]
        self.assertEqual(self.names("coleccion", field="text"), inside)
        self.assertEqual(self.names("coleccion"), [])
        category = self.cat.categories()[0]
        self.assertEqual(category[1:], ("Música", 4))
        self.assertEqual(self.names(category_id=category[0]), inside)
        self.cat.annotate([folder], description="")
        self.assertEqual(self.cat.node(folder).category, "Música")
        self.assertIsNone(self.cat.node(folder).description)
        self.cat.delete_category(category[0])
        self.assertIsNone(self.cat.node(folder).category)
        self.check_fts()

    def test_disks(self):
        second = scanner.scan(self.cat, self.tmp / "disk", "Uno")
        self.assertEqual(self.cat.disk(second.disk_id).name, "Uno (2)")
        self.assertEqual(self.cat.rename_disk(second.disk_id, "Dos"), "Dos")
        self.assertEqual(self.names("dos"), ["Dos"])
        self.cat.delete_disk(self.disk.disk_id)
        self.assertEqual([d.name for d in self.cat.disks()], ["Dos"])
        self.check_fts()

    def test_opening_other_files(self):
        text = self.tmp / "x.txt"
        text.write_text("hello " * 200)
        other = self.tmp / "other.db"
        db = sqlite3.connect(other)
        db.execute("CREATE TABLE a(b)")
        db.close()
        for path in (text, other, self.tmp / "none"):
            with self.assertRaises(CatalogError):
                Catalog(path)

    def test_export(self):
        self.cat.annotate([self.paths()["/LEEME.TXT"].id], description="<b>&")
        export.to_csv(self.cat, self.tmp / "o.csv")
        with open(self.tmp / "o.csv", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))
        self.assertEqual(len(rows) - 1, len(self.paths()))
        self.assertIn("/Música/Rock/Canción 1.mp3", [r[1] for r in rows])
        export.to_html(self.cat, self.tmp / "o.html")
        html = (self.tmp / "o.html").read_text("utf-8")
        self.assertIn("&lt;b&gt;&amp;", html)
        with self.assertRaises(Cancelled):
            export.to_csv(self.cat, self.tmp / "o.csv", cancelled=lambda: True)
        self.assertTrue((self.tmp / "o.csv").stat().st_size)
        self.assertFalse((self.tmp / "o.csv.part").exists())


class MigrationTest(Base):
    def test_version_1(self):
        """A catalog of the first version keeps everything and gains the new columns."""
        old = self.tmp / "old.diskalog"
        db = sqlite3.connect(old)
        db.executescript(catalog.SCHEMA + f"""
            PRAGMA application_id={catalog.APPLICATION_ID}; PRAGMA user_version=1;
            INSERT INTO node(id, parent_id, disk_id, kind, name, description, name_key, text_key)
            VALUES (1, NULL, 1, 'disk', 'Viejo', 'nota', 'viejo', 'nota'),
                   (2, 1, 1, 'file', 'carta.txt', NULL, 'carta.txt', '');
            INSERT INTO disk(id, node_id, source) VALUES (1, 1, '/x');
            INSERT INTO node_fts(node_fts) VALUES ('rebuild');""")
        db.close()
        for _again in range(2):
            with Catalog(old) as cat:
                self.assertEqual(cat._value("PRAGMA user_version"), catalog.SCHEMA_VERSION)
                self.assertEqual(cat.disks()[0].details, 1)
                self.assertEqual([n.name for n in cat.search("carta")], ["carta.txt"])
                cat.annotate([1], description="otra")
                self.assertEqual([n.name for n in cat.search("otra", field="text")], ["Viejo"])


class MediaTest(Base):
    def setUp(self):
        super().setUp()
        self.root = self.tmp / "media"
        self.root.mkdir()

    def scan(self, **options):
        options = {"thumbnails": True, "fingerprints": True, **options}
        return scanner.scan(self.cat, self.root, "Media", **options)

    def meta(self, path):
        return json.loads(self.paths()[path].meta or "{}")

    def make_photo(self, name="foto.jpg", color="red"):
        from PIL import Image
        exif = Image.Exif()
        exif[0x010F], exif[0x0110], exif[0x0112] = "Canon", "Canon EOS 5D", 6
        exif[0x0132] = "2019:07:14 10:20:30"
        Image.new("RGB", (800, 600), color).save(self.root / name, exif=exif)

    def test_photo(self):
        from PIL import Image
        self.make_photo()
        Image.new("RGBA", (300, 100)).save(self.root / "clear.png")
        (self.root / "broken.jpg").write_bytes(b"\xff\xd8\xff\xe0 nothing here")
        result = self.scan()
        self.assertEqual(result.errors, 0)
        self.assertEqual(self.meta("/foto.jpg"), {
            "width": 600, "height": 800, "taken": "2019-07-14 10:20", "camera": "Canon EOS 5D"})
        self.assertEqual(self.meta("/broken.jpg"), {})
        thumb = Image.open(io.BytesIO(self.cat.thumbnail(self.paths()["/foto.jpg"].id)))
        self.assertEqual(thumb.size, (192, 256))
        self.assertIsNotNone(self.cat.thumbnail(self.paths()["/clear.png"].id))
        self.assertEqual(self.names("canon", field="text"), ["foto.jpg"])
        self.cat.annotate([self.paths()["/foto.jpg"].id], description="mar")
        self.assertEqual(self.names("canon mar", field="text"), ["foto.jpg"])
        self.assertIn("Canon EOS 5D", details.summary(self.paths()["/foto.jpg"]))

    def test_update_reuses_what_is_known(self):
        self.make_photo()
        self.make_photo("otra.jpg")
        first = self.scan()
        before = self.cat.thumbnail(self.paths()["/foto.jpg"].id)
        self.make_photo("otra.jpg", "blue")
        os.utime(self.root / "otra.jpg", (1, 1))
        with mock.patch.object(probe.Prober, "probe", return_value=({"width": 1}, b"new")) as call:
            self.scan(disk_id=first.disk_id)
        self.assertEqual([Path(c.args[0]).name for c in call.call_args_list], ["otra.jpg"])
        paths = self.paths()
        self.assertEqual(self.cat.thumbnail(paths["/foto.jpg"].id), before)
        self.assertEqual(self.cat.thumbnail(paths["/otra.jpg"].id), b"new")
        self.assertEqual(self.cat._value("SELECT count(*) FROM thumbnail"), 2)
        self.cat.delete_disk(first.disk_id)
        self.assertEqual(self.cat._value("SELECT count(*) FROM thumbnail"), 0)

    def test_audio_video_pdf(self):
        import cairo
        import gi
        gi.require_version("Gst", "1.0")
        from gi.repository import Gst
        from mutagen.id3 import TALB, TIT2, TPE1
        from mutagen.wave import WAVE
        sound = self.root / "tema.wav"
        with wave.open(str(sound), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(1)
            w.setframerate(8000)
            w.writeframes(b"\x80" * 8000 * 65)
        tagged = WAVE(sound)
        tagged.add_tags()
        for frame in (TIT2(3, "Título"), TPE1(3, "Autora"), TALB(3, "Disco")):
            tagged.tags.add(frame)
        tagged.save()
        surface = cairo.PDFSurface(str(self.root / "doc.pdf"), 200, 100)
        surface.set_metadata(cairo.PDFMetadata.TITLE, "Contrato")
        cairo.Context(surface).show_page()
        cairo.Context(surface).show_page()
        surface.finish()
        Gst.init(None)
        pipeline = Gst.parse_launch(
            "videotestsrc num-buffers=50 ! video/x-raw,width=320,height=240,framerate=25/1 ! "
            f"jpegenc ! avimux ! filesink location={self.root}/clip.avi")
        pipeline.set_state(Gst.State.PLAYING)
        pipeline.get_bus().timed_pop_filtered(10 * Gst.SECOND, Gst.MessageType.EOS)
        pipeline.set_state(Gst.State.NULL)

        self.scan()
        found = self.meta("/tema.wav")
        self.assertEqual(found["duration"], 65)
        self.assertEqual(self.meta("/doc.pdf"), {"pages": 2, "title": "Contrato"})
        clip = self.meta("/clip.avi")
        self.assertEqual((clip["width"], clip["height"], clip["duration"]), (320, 240, 2))
        for name in ("/doc.pdf", "/clip.avi"):
            self.assertTrue(self.cat.thumbnail(self.paths()[name].id), name)

    def test_helper_crash_and_hang(self):
        self.make_photo()
        path = str(self.root / "foto.jpg")
        with probe.Prober() as prober:
            self.assertEqual(prober.probe(path, "image/jpeg")[0]["height"], 800)
            os.kill(prober.process.pid, signal.SIGKILL)
            prober.process.wait()
            self.assertEqual(prober.probe(path, "image/jpeg")[0]["height"], 800)
            os.kill(prober.process.pid, signal.SIGSTOP)
            with mock.patch.object(probe, "TIMEOUT", 0.3):
                self.assertEqual(prober.probe(path, "image/jpeg"), ({}, None))
            self.assertEqual(prober.probe(path, "image/jpeg")[0]["height"], 800)

    def test_duplicates(self):
        big = bytes(range(256)) * 8192          # 2 MB, sampled
        (self.root / "a.bin").write_bytes(big)
        (self.root / "copia.bin").write_bytes(big)
        (self.root / "distinto.bin").write_bytes(b"!" + big[1:])
        (self.root / "vacio").write_bytes(b"")
        (self.root / "vacio2").write_bytes(b"")

        def groups(*args):
            return [[n.name for n in g] for g in self.cat.duplicates(*args)[0]]
        self.scan()
        self.assertEqual([sorted(g) for g in groups("content", False)], [["a.bin", "copia.bin"]])
        self.assertEqual(groups("content", True), [])
        self.assertEqual(groups("name", False), [])
        self.scan()
        self.assertEqual(sorted(g[0] for g in groups("name", True)),
                         ["a.bin", "copia.bin", "distinto.bin"])
        self.assertTrue(self.cat.duplicates("name", True, 1, 2)[1])

    def make_with(self, *command):
        if not shutil.which(command[0]):
            self.skipTest(f"{command[0]} is not installed")
        subprocess.run(command, check=True, capture_output=True, cwd=self.tmp)

    def content(self):
        folder = self.tmp / "pkg"
        (folder / "usr/share").mkdir(parents=True)
        (folder / "usr/share/niño.txt").write_text("hola")
        return folder

    def test_iso(self):
        self.content()
        self.make_with("genisoimage", "-quiet", "-J", "-R", "-o", "media/cd.iso", "pkg")
        self.assertEqual(self.scan().errors, 0)
        self.assertEqual(self.paths()["/cd.iso/usr/share/niño.txt"].size, 4)

    def test_7z_and_damaged(self):
        self.content()
        self.make_with("bsdtar", "-c", "-f", "media/x.7z", "--format=7zip", "pkg")
        (self.root / "bad.rpm").write_bytes(b"nothing" * 100)
        (self.root / "bad.deb").write_bytes(b"!<arch>\nxx")
        self.assertEqual(self.scan().errors, 2)
        self.assertIn("/x.7z/pkg/usr/share/niño.txt", self.paths())

    def test_deb(self):
        folder = self.content()
        (folder / "DEBIAN").mkdir()
        (folder / "DEBIAN/control").write_text(
            "Package: x\nVersion: 1\nArchitecture: all\nMaintainer: x <x@example.com>\n"
            "Description: x\n")
        # Several sizes: "ar" pads the odd ones, which must not reach the decompressor.
        for length in range(4, 9):
            (folder / "usr/share/niño.txt").write_bytes(os.urandom(length))
            self.make_with("dpkg-deb", "--root-owner-group", "-b", "pkg", f"media/{length}.deb")
        self.assertEqual(self.scan().errors, 0)
        self.assertEqual(self.paths()["/7.deb/usr/share/niño.txt"].size, 7)


class LegacyTest(Base):
    """The sample was written by the unmodified savecat.c of GTKtalog 1.0.4."""

    sample = DATA / "original-1.0.4.catalog"

    def test_import(self):
        self.assertEqual(legacy.import_catalog(self.cat, self.sample), 2)
        cd, disk = self.cat.disks()
        self.assertEqual((cd.name, cd.media, cd.scanned_at), ("CD-001", "optical", 1000000000))
        self.assertEqual((disk.name, disk.source), ("Respaldo", "/mnt/zip"))
        paths = self.paths(cd.id)
        self.assertEqual(sorted(paths), [
            "/despues.txt", "/enlace", "/playa", "/playa/grande.iso", "/playa/niños.jpg",
            "/roto", "/src.tar.gz", "/src.tar.gz/src", "/src.tar.gz/src/ln",
            "/src.tar.gz/src/main.c", "/src.tar.gz/src/z.c", "/vacio"])
        photo = paths["/playa/niños.jpg"]
        self.assertEqual((photo.size, photo.mtime, photo.mime, photo.category, photo.description,
                          photo.info), (123456, 1000000002, "image/jpeg", "Fotos",
                                        "Fotos del viaje", "640x480"))
        self.assertEqual(paths["/playa"].size, 4000123456)
        self.assertEqual(paths["/enlace"].link_target, "playa/x")
        self.assertEqual(paths["/src.tar.gz/src/ln"].link_target, "main.c")
        self.assertEqual(paths["/src.tar.gz"].kind, "archive")
        self.assertEqual(self.cat.node(cd.node_id).description, "Fotos del viaje")
        self.assertEqual(self.names("cancion favorita", field="text"), ["cancion.mp3"])
        self.assertEqual((cd.files, cd.dirs), (6, 2))
        self.check_fts()

    def test_format_3(self):
        """Written by the unmodified savecat.c of GTKtalog 0.1.4; also without compression."""
        sample = DATA / "original-0.1.4.catalog"
        data = sample.read_bytes()
        plain = self.tmp / "plain"
        plain.write_bytes(b"\x0a\0\0\0gtktalog 3" + gzip.decompress(data[16:]))
        for path in (sample, plain):
            with self.subTest(path=path.name), Catalog(
                    self.tmp / f"{path.name}.db", create=True) as cat:
                self.assertEqual(legacy.import_catalog(cat, path), 2)
                paths = {p: n for _d, p, n in cat.walk()}
                self.assertEqual(sorted(paths), [
                    "/cancion.mp3", "/despues.txt", "/enlace", "/playa", "/playa/grande.iso",
                    "/playa/niños.jpg", "/vacio"])
                photo = paths["/playa/niños.jpg"]
                self.assertEqual((photo.size, photo.mtime, photo.category, photo.description,
                                  photo.info), (123456, 1000000002, "Fotos", "Fotos del viaje",
                                                "640x480"))
                self.assertEqual(paths["/enlace"].link_target, "playa/x")

    def test_import_twice(self):
        legacy.import_catalog(self.cat, self.sample)
        legacy.import_catalog(self.cat, self.sample)
        self.assertEqual([d.name for d in self.cat.disks()],
                         ["CD-001", "CD-001 (2)", "Respaldo", "Respaldo (2)"])
        self.assertEqual(len(self.cat.categories()), 2)

    def test_damaged(self):
        data = self.sample.read_bytes()
        for size in (0, 3, 16, 17, 60, len(data) // 2, len(data) - 12):
            bad = self.tmp / "bad"
            bad.write_bytes(data[:size])
            with self.subTest(size=size), self.assertRaises(CatalogError):
                legacy.import_catalog(self.cat, bad)
        self.assertEqual(self.cat.disks(), [])
        self.assertEqual(self.cat.categories(), [])


class SettingsTest(Base):
    def test_first_builds(self):
        """The settings of the builds called GTKtalog are used until there are new ones."""
        from diskalog.ui import app
        old = self.tmp / "gtktalog/settings.ini"
        old.parent.mkdir()
        old.write_text("[main]\ncatalog=/x/viejo.gtktalog\n")
        with mock.patch.object(app.GLib, "get_user_config_dir", return_value=str(self.tmp)):
            settings = app.Settings()
            self.assertEqual(settings.get("catalog"), "/x/viejo.gtktalog")
            settings.set("width", 900)
            self.assertEqual(app.Settings().get("catalog"), "/x/viejo.gtktalog")
        self.assertNotIn("width", old.read_text())


class UtilTest(unittest.TestCase):
    def test_format(self):
        self.assertEqual(format_size(999), "999 B")
        self.assertIn("MB", format_size(999_960))
        self.assertLess(natural_key("file2"), natural_key("file10"))
        sorted(["1a", "a1", "", "²", "10", "b"], key=natural_key)


if __name__ == "__main__":
    unittest.main()
