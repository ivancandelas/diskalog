# SPDX-License-Identifier: GPL-2.0-or-later
"""Drive the real interface on a throwaway display. Run it with tests/run_ui.sh."""
import faulthandler
import os
import subprocess
import sys
import tempfile
import time
import traceback
import zipfile
from pathlib import Path

from gi.repository import GLib
from PIL import Image

from diskalog.util import Cancelled
from diskalog.ui.app import Adw, Application, Gtk
from diskalog.ui.tasks import TaskDialog
from diskalog.ui.volumes import Volume

SAMPLE = Path(__file__).parent / "data/original-1.0.4.catalog"
SHOTS = os.environ.get("SHOTS")
failures = []


def make_disk():
    root = Path(tempfile.mkdtemp(dir=os.environ["XDG_CACHE_HOME"])) / "Fotos 2019"
    for folder in ("Playa/Día 1", "Playa/Día 2", "Montaña", "Vacía"):
        (root / folder).mkdir(parents=True)
    for number in range(1, 13):
        Image.linear_gradient("L").rotate(number * 30).resize((300 + number * 10, 200)).save(
            root / f"Playa/foto {number}.jpg", comment=b"x" * number * 4000)
    (root / "Playa/Día 1/Canción.mp3").write_bytes(b"m" * 3_000_000)
    (root / "leeme.txt").write_text("hola")
    with zipfile.ZipFile(root / "respaldo.zip", "w") as z:
        z.writestr("docs/contrato.pdf", "p" * 5000)
    return root


def wait_for_cancel(_catalog, progress, cancelled):
    while not cancelled():
        progress(1234, "/media/Fotos 2019/Playa")
        time.sleep(0.02)
    raise Cancelled


def shot(name):
    if SHOTS:
        subprocess.run(["import", "-window", "root", f"{SHOTS}/{name}.png"], check=False)


def names(window):
    return [r.node.name for r in window.store]


def steps(app):
    """Each yield waits: a number of ms, or a condition that must become true."""
    window = app.props.active_window
    yield 500
    assert window.stack.get_visible_child_name() == "welcome"
    shot("1-welcome")
    window.import_file(str(SAMPLE))
    yield lambda: window.store.get_n_items() == 2 and not window.task
    window._add_disk()
    yield 500
    shot("2-add")
    window.get_visible_dialog().close()
    root = make_disk()
    volume = Volume(root.name, str(root), None, "folder", None, None)
    options = {"read_archives": True, "read_details": True, "thumbnails": True,
               "fingerprints": True}
    window.scan(volume, root.name, options)
    yield lambda: not window.task and window.current is not None
    assert names(window) == ["Montaña", "Playa", "Vacía", "leeme.txt", "respaldo.zip"], names(window)
    playa = next(r.node for r in window.store if r.node.name == "Playa")
    window.go_to(playa.id)
    yield 600
    assert names(window)[:4] == ["Día 1", "Día 2", "foto 1.jpg", "foto 2.jpg"], names(window)
    assert window.tree_selection.get_selected_item().get_item().node_id == playa.id
    shot("3-browse")
    window.grid_button.set_active(True)
    yield 500
    assert window.stack.get_visible_child_name() == "grid"
    assert window._thumbnail(window.store.get_item(2).node).get_width() == 256
    shot("12-grid")
    window._properties(window.store.get_item(2).node.id)
    yield 500
    shot("13-photo")
    window.get_visible_dialog().close()
    window.grid_button.set_active(False)
    window.list.sort_by_column(window.columns["size"], Gtk.SortType.DESCENDING)
    yield 100
    assert names(window)[2] == "foto 12.jpg", names(window)
    window.list.sort_by_column(window.columns["name"], Gtk.SortType.ASCENDING)

    window.activate_action("win.properties", GLib.Variant("x", playa.id))
    yield 500
    dialog = window.get_visible_dialog()
    dialog.new_category.set_text("Vacaciones")
    dialog.description.set_text("Viaje a la costa")
    dialog.recursive.set_active(True)
    yield 200
    shot("4-properties")
    dialog._save()
    yield 400
    assert all(r.node.category == "Vacaciones" for r in window.store)
    # Emptying nothing and saving must change nothing, even recursively.
    window._properties(window.store.get_item(0).node.parent_id)
    yield 200
    dialog = window.get_visible_dialog()
    dialog._save()
    yield 300
    assert all(r.node.description == "Viaje a la costa" for r in window.store)

    for mode, text, expected in ((0, "cancion", ["Canción.mp3", "cancion.mp3"]),
                                 (1, "contrato.*", ["contrato.pdf"]),
                                 (2, r"foto 1\d", ["foto 10.jpg", "foto 11.jpg", "foto 12.jpg"])):
        window._show_search()
        window.search_mode.set_selected(mode)
        window.search_entry.set_text(text)
        yield lambda e=expected: sorted(names(window)) == e
    shot("5-search")
    window.search_entry.set_text("(")
    yield lambda: window.stack.get_visible_child_name() == "no-results"
    shot("6-bad-regex")
    window.search_mode.set_selected(0)
    window.search_entry.set_text("contrato")
    yield lambda: names(window) == ["contrato.pdf"]
    window._show_location(window.store.get_item(0).node.id)
    yield 300
    assert not window.searching and names(window) == ["contrato.pdf"]
    assert window._selected_nodes()[0].name == "contrato.pdf"

    node = window.catalog.node(playa.id)
    window._popup(window.list, 200, 100, node)
    yield 400
    shot("7-menu")
    window.popover.popdown()
    window._update_disk(playa.id)
    yield 400
    dialog = window.get_visible_dialog()
    assert dialog.choice.path == str(root) and dialog.accept.get_sensitive()
    dialog._on_accept()
    yield lambda: not window.task and len(names(window)) == 5
    assert any(r.node.category == "Vacaciones" for r in window.store)

    kept = window.current
    window.scan(volume, "Copia", options)
    yield lambda: not window.task and window.current != kept
    window.activate_action("win.duplicates")
    dialog = window.get_visible_dialog()
    yield lambda: dialog.stack.get_visible_child_name() == "list"
    dialog.mode.set_selected(1)
    yield lambda: dialog.stack.get_visible_child_name() == "list" and "CD-001" in dialog.status.get_label()
    yield 400
    shot("14-duplicates")
    target = dialog.store.get_item(1).node
    dialog._on_activate(None, 1)
    yield 500
    assert window._selected_nodes()[0].id == target.id
    window.catalog.delete_disk(window.catalog.node(window.current).disk_id)
    window._reload()
    window.go_to(next(r.node.id for r in window.store if r.node.name not in ("CD-001", "Respaldo")))

    window.activate_action("win.categories")
    yield 400
    shot("8-categories")
    window.get_visible_dialog().close()
    app.activate_action("about")
    yield 300
    window.get_visible_dialog().close()
    window._delete_disk(window.current)
    yield 300
    question = window.get_visible_dialog()
    question.emit("response", "accept")
    question.force_close()
    yield lambda: not window.task and window.store.get_n_items() == 2
    assert window.get_visible_dialog() is None

    # Tasks of any length must leave no dialog behind, or the window cannot be closed.
    for length in (0, 0.25, 0.32, 0.45, 1.2):
        finished = []
        TaskDialog(window, "Prueba", lambda _c, _p, _x, t=length: time.sleep(t), finished.append)
        yield lambda: finished
        yield 400
        assert window.get_visible_dialog() is None and window.task is None, length
    TaskDialog(window, "Prueba", wait_for_cancel, finished.append)
    yield 1000
    shot("11-progress")
    window.close()
    assert window.is_visible()
    window.task.button.emit("clicked")
    yield lambda: window.task is None
    window.set_default_size(420, 640)
    yield 700
    shot("9-narrow")
    Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
    window.set_default_size(1100, 700)
    yield 600
    window.go_to(window.store.get_item(0).node.id)
    yield 300
    shot("10-dark")
    window.close()


def drive(app):
    script = steps(app)

    def advance():
        try:
            wait = next(script)
        except StopIteration:
            return
        except Exception:
            fail()
            return
        if callable(wait):
            poll(wait, 60)
        else:
            GLib.timeout_add(wait, once(advance))

    def poll(condition, tries):
        try:
            ready = condition()
        except Exception:
            fail()
            return
        if ready:
            advance()
        elif tries:
            GLib.timeout_add(100, once(lambda: poll(condition, tries - 1)))
        else:
            print("timed out at line", script.gi_frame.f_lineno)
            shot("failure")
            fail()

    def fail():
        traceback.print_exc()
        failures.append(1)
        app.quit()

    def once(call):
        return lambda: call() or False
    advance()


def hook(kind, value, trace):
    traceback.print_exception(kind, value, trace)
    failures.append(1)


sys.excepthook = hook
faulthandler.dump_traceback_later(35)   # shows where it is stuck, if it is
app = Application()
app.connect_after("activate", drive)
app.run([])
print("FAILED" if failures else "OK")
sys.exit(bool(failures))
