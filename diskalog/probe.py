# SPDX-License-Identifier: GPL-2.0-or-later
"""Details and thumbnails of photos, audio, video and PDF.

The libraries that read media can crash or hang on damaged files, so they run in
a helper process ("python3 -m diskalog.probe") that is replaced when that happens.
Requests and answers are JSON lines. Every library is optional.
"""
import base64
import io
import json
import os
import select
import subprocess
import sys
import time

from . import bundle

THUMB_SIZE = 256
TIMEOUT = 20


def supported(mime):
    return bool(mime) and (mime.startswith(("image/", "audio/", "video/"))
                           or mime == "application/pdf")


# Parent side

class Prober:
    def __init__(self, details=True, thumbnails=False):
        self.details, self.thumbnails = details, thumbnails
        self.process = None
        self.buffer = b""

    def _start(self):
        env = bundle.environment()
        package_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env["PYTHONPATH"] = os.pathsep.join(
            p for p in (package_parent, env.get("PYTHONPATH")) if p)
        self.buffer = b""
        self.process = subprocess.Popen(
            [sys.executable, "-m", "diskalog.probe"], env=env, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)

    def probe(self, path, mime, check=lambda: None):
        """(details dict, JPEG bytes or None). Never fails because of the file.

        check() is called while waiting and may raise to cancel.
        """
        if not supported(mime):
            return {}, None
        if self.process is None or self.process.poll() is not None:
            self.close()
            self._start()
        request = {"path": path, "mime": mime, "details": self.details,
                   "thumbnail": self.thumbnails}
        try:
            self.process.stdin.write(json.dumps(request).encode() + b"\n")
            line = self._read_line(check)
            if line is None:
                raise ValueError("no answer")
            answer = json.loads(line)
        except (OSError, ValueError):
            self.close()
            return {}, None
        thumb = answer.get("thumbnail")
        return answer.get("details") or {}, base64.b64decode(thumb) if thumb else None

    def _read_line(self, check):
        deadline = time.monotonic() + TIMEOUT
        while b"\n" not in self.buffer:
            check()
            if time.monotonic() > deadline:
                return None
            if select.select([self.process.stdout], [], [], 0.2)[0]:
                data = self.process.stdout.read(1 << 16)
                if not data:
                    return None
                self.buffer += data
        line, self.buffer = self.buffer.split(b"\n", 1)
        return line

    def close(self):
        if self.process:
            self.process.kill()
            self.process.stdin.close()
            self.process.stdout.close()
            self.process.wait()
            self.process = None

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()


# Helper side

def _text(value):
    value = str(value).replace("\0", "").strip() if value is not None else ""
    return value[:500] or None


def _jpeg(image):
    from PIL import Image
    if image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info:
        image = image.convert("RGBA")
        background = Image.new("RGB", image.size, "white")
        background.paste(image, mask=image.getchannel("A"))
        image = background
    image = image.convert("RGB")
    image.thumbnail((THUMB_SIZE, THUMB_SIZE))
    out = io.BytesIO()
    image.save(out, "JPEG", quality=80, optimize=True)
    return out.getvalue()


def _probe_image(path, want_thumb):
    from PIL import Image, ImageOps
    with Image.open(path) as image:
        exif = image.getexif()
        width, height = image.size
        if exif.get(0x0112, 1) in (5, 6, 7, 8):   # shown rotated by a quarter turn
            width, height = height, width
        maker, model = _text(exif.get(0x010F)), _text(exif.get(0x0110))
        if maker and model and model.lower().startswith(maker.split()[0].lower()):
            maker = None
        taken = _text(exif.get_ifd(0x8769).get(0x9003) or exif.get(0x0132))
        if taken and len(taken) >= 16 and taken[:4].isdigit() and taken[:4] != "0000":
            taken = taken[:10].replace(":", "-") + taken[10:16]
        else:
            taken = None
        details = {"width": width, "height": height, "taken": taken,
                   "camera": " ".join(t for t in (maker, model) if t)}
        thumb = None
        if want_thumb:
            try:
                image.draft("RGB", (THUMB_SIZE * 2, THUMB_SIZE * 2))
                image.thumbnail((THUMB_SIZE * 2, THUMB_SIZE * 2))
                thumb = _jpeg(ImageOps.exif_transpose(image))
            except Exception:
                pass   # truncated picture: its details are still good
        return details, thumb


def _probe_audio(path):
    import mutagen
    audio = mutagen.File(path, easy=True)
    if audio is None:
        return {}

    def tag(name):
        try:
            return _text((audio.tags or {}).get(name, [None])[0])
        except (KeyError, IndexError, ValueError):
            return None
    return {"artist": tag("artist"), "title": tag("title"), "album": tag("album"),
            "year": (tag("date") or "")[:4], "genre": tag("genre"),
            "duration": round(getattr(audio.info, "length", 0))}


def _gst():
    import gi
    gi.require_version("Gst", "1.0")
    gi.require_version("GstPbutils", "1.0")
    from gi.repository import Gst, GstPbutils
    if not Gst.is_initialized():
        Gst.init(None)
    return Gst, GstPbutils


def _uri(path):
    from pathlib import Path
    return Path(path).as_uri()


def _probe_media(path):
    Gst, GstPbutils = _gst()
    info = GstPbutils.Discoverer.new(10 * Gst.SECOND).discover_uri(_uri(path))
    details = {"duration": round(info.get_duration() / Gst.SECOND)}
    video = info.get_video_streams()
    if video:
        details.update(width=video[0].get_width(), height=video[0].get_height())
        caps = video[0].get_caps()
        if caps:
            details["codec"] = _text(GstPbutils.pb_utils_get_codec_description(caps))
    tags = info.get_tags()
    if tags:
        for key in ("title", "artist"):
            found, value = tags.get_string(key)
            if found:
                details[key] = _text(value)
    return details


def _video_thumbnail(path):
    from PIL import Image
    Gst, _pbutils = _gst()
    pipeline = Gst.parse_launch(
        "uridecodebin name=source ! videoconvert ! videoscale ! appsink name=sink "
        f"caps=video/x-raw,format=RGB,width={THUMB_SIZE},pixel-aspect-ratio=1/1")
    pipeline.get_by_name("source").set_property("uri", _uri(path))
    try:
        pipeline.set_state(Gst.State.PAUSED)
        if pipeline.get_state(8 * Gst.SECOND)[0] != Gst.StateChangeReturn.SUCCESS:
            return None
        found, duration = pipeline.query_duration(Gst.Format.TIME)
        if found and duration > 0:   # the first frame is often black
            pipeline.seek_simple(Gst.Format.TIME, Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT,
                                 duration // 5)
            pipeline.get_state(5 * Gst.SECOND)
        sample = pipeline.get_by_name("sink").emit("pull-preroll")
        if sample is None:
            return None
        caps = sample.get_caps().get_structure(0)
        width, height = caps.get_value("width"), caps.get_value("height")
        data = sample.get_buffer().extract_dup(0, sample.get_buffer().get_size())
        stride = (width * 3 + 3) // 4 * 4
        return _jpeg(Image.frombytes("RGB", (width, height), data, "raw", "RGB", stride))
    finally:
        pipeline.set_state(Gst.State.NULL)


def _probe_pdfium(path, want_thumb):
    """Used where Poppler is not available, as in the Flatpak."""
    import pypdfium2
    document = pypdfium2.PdfDocument(path)
    found = document.get_metadata_dict()
    details = {"pages": len(document), "title": _text(found.get("Title")),
               "artist": _text(found.get("Author"))}
    thumb = None
    if want_thumb and len(document):
        page = document[0]
        thumb = _jpeg(page.render(scale=THUMB_SIZE / max(*page.get_size(), 1)).to_pil())
    return details, thumb


def _probe_pdf(path, want_thumb):
    try:
        import gi
        gi.require_version("Poppler", "0.18")
        from gi.repository import Poppler
    except (ImportError, ValueError):
        return _probe_pdfium(path, want_thumb)
    document = Poppler.Document.new_from_file(_uri(path), None)
    details = {"pages": document.get_n_pages(), "title": _text(document.get_title()),
               "artist": _text(document.get_author())}
    thumb = None
    if want_thumb and document.get_n_pages():
        import cairo
        from PIL import Image
        page = document.get_page(0)
        width, height = page.get_size()
        scale = THUMB_SIZE / max(width, height, 1)
        surface = cairo.ImageSurface(cairo.FORMAT_RGB24, max(1, int(width * scale)),
                                     max(1, int(height * scale)))
        context = cairo.Context(surface)
        context.set_source_rgb(1, 1, 1)
        context.paint()
        context.scale(scale, scale)
        page.render(context)
        surface.flush()
        thumb = _jpeg(Image.frombuffer(
            "RGB", (surface.get_width(), surface.get_height()), bytes(surface.get_data()),
            "raw", "BGRX", surface.get_stride(), 1))
    return details, thumb


def _answer(request):
    path, mime, want_thumb = request["path"], request["mime"], request["thumbnail"]
    details, thumb = {}, None

    def attempt(call, *args):
        try:
            return call(*args)
        except Exception:   # a missing library or a damaged file: no details
            return None
    if mime.startswith("image/"):
        details, thumb = attempt(_probe_image, path, want_thumb) or ({}, None)
    elif mime == "application/pdf":
        details, thumb = attempt(_probe_pdf, path, want_thumb) or ({}, None)
    elif mime.startswith("audio/"):
        if request["details"]:
            details = attempt(_probe_audio, path) or attempt(_probe_media, path) or {}
    else:
        if request["details"]:
            details = attempt(_probe_media, path) or {}
        if want_thumb:
            thumb = attempt(_video_thumbnail, path)
    details = {k: v for k, v in details.items() if v} if request["details"] else {}
    return {"details": details, "thumbnail": base64.b64encode(thumb).decode() if thumb else None}


def main():
    # Libraries may print; keep the real output only for the answers.
    out = os.fdopen(os.dup(1), "wb", buffering=0)
    os.dup2(2, 1)
    os.nice(5)
    for line in sys.stdin.buffer:
        out.write(json.dumps(_answer(json.loads(line))).encode() + b"\n")


if __name__ == "__main__":
    main()
