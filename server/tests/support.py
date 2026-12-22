"""Test support: media factories and the helper that points the app at a
throwaway library.

Everything here writes real files that the server then reads with the same
code paths as in production (Pillow for photos, ffprobe/ffmpeg for video),
so a test exercises real parsing rather than a mock of it.
"""
from __future__ import annotations

import io
import os
import sqlite3
import subprocess
import time
from fractions import Fraction
from pathlib import Path

from PIL import Image, TiffImagePlugin

try:  # HEIC writing needs the same plugin the server registers
    import pillow_heif

    pillow_heif.register_heif_opener()
    HEIC_WRITE = True
except Exception:  # pragma: no cover - plugin missing
    HEIC_WRITE = False


def repo_root() -> Path:
    """The repository root: the first parent holding contracts/ (tests may
    run from a copy, e.g. mutmut's server/mutants/)."""
    for parent in Path(__file__).resolve().parents:
        if (parent / "contracts").is_dir():
            return parent
    raise RuntimeError("contracts/ not found above " + str(Path(__file__).resolve()))


# ---------- pointing app.py at a library ----------

def point_app_at(chitra, media: Path, cache: Path, setattr_=setattr) -> None:
    """Re-point every path global app.py computed at import time.

    app.py reads PHOTO_ROOT/CACHE_DIR once, at import; tests may import it
    in any order, so each library is installed by assigning the globals the
    functions look up at call time. `setattr_` lets a pytest monkeypatch undo
    the change after the test.
    """
    media, cache = Path(media), Path(cache)
    media.mkdir(parents=True, exist_ok=True)
    (cache / "thumbs").mkdir(parents=True, exist_ok=True)
    (cache / "previews").mkdir(parents=True, exist_ok=True)
    setattr_(chitra, "MEDIA_ROOT", media.resolve())
    setattr_(chitra, "CACHE_DIR", cache)
    setattr_(chitra, "THUMB_DIR", cache / "thumbs")
    setattr_(chitra, "PREVIEW_DIR", cache / "previews")
    setattr_(chitra, "DB_PATH", cache / "index.db")


# ---------- EXIF helpers ----------

def _rational(x: float) -> TiffImagePlugin.IFDRational:
    f = Fraction(x).limit_denominator(1_000_000)
    return TiffImagePlugin.IFDRational(f.numerator, f.denominator)


def _dms(value: float) -> tuple:
    value = abs(value)
    d = int(value)
    m = int((value - d) * 60)
    s = (value - d - m / 60) * 3600
    return (_rational(d), _rational(m), _rational(round(s, 4)))


def exif_bytes(*, taken: str | None = None, digitized: str | None = None,
               top_datetime: str | None = None, make: str | None = None,
               model: str | None = None, gps: tuple[float, float] | None = None,
               orientation: int | None = None, exposure: dict | None = None) -> bytes:
    """EXIF block with the tags the server reads, where they really live:
    dates in the Exif sub-IFD (0x8769), GPS in the GPS IFD (0x8825)."""
    exif = Image.Exif()
    if make is not None:
        exif[271] = make
    if model is not None:
        exif[272] = model
    if top_datetime is not None:
        exif[306] = top_datetime
    if orientation is not None:
        exif[0x0112] = orientation
    sub = exif.get_ifd(0x8769)
    if taken is not None:
        sub[36867] = taken
    if digitized is not None:
        sub[36868] = digitized
    for tag, value in (exposure or {}).items():
        sub[tag] = value
    if gps is not None:
        lat, lng = gps
        g = exif.get_ifd(0x8825)
        g[1] = "N" if lat >= 0 else "S"
        g[2] = _dms(lat)
        g[3] = "E" if lng >= 0 else "W"
        g[4] = _dms(lng)
    return exif.tobytes()


def xmp_packet(date: str, tag: str = "exif:DateTimeOriginal", element: bool = False) -> bytes:
    body = (f"<{tag}>{date}</{tag}>" if element else f'<rdf:Description {tag}="{date}"/>')
    return (b'<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>'
            b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF>' + body.encode()
            + b"</rdf:RDF></x:xmpmeta><?xpacket end=\"w\"?>")


# ---------- photo factories ----------

def jpeg(path: Path | str, size=(64, 48), color=(120, 40, 40), *, quality=85,
         xmp: bytes | None = None, **exif) -> Path:
    """A real JPEG. Keyword arguments become EXIF (see exif_bytes)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", size, color)
    # A gradient, so resizes and rotations are observable in pixels.
    for x in range(0, size[0], max(1, size[0] // 8)):
        for y in range(size[1]):
            im.putpixel((x, y), (255, 255, 255))
    kw = {"quality": quality}
    if exif:
        kw["exif"] = exif_bytes(**exif)
    if xmp is not None:
        kw["xmp"] = xmp
    im.save(path, "JPEG", **kw)
    return path


def jpeg_bytes(size=(64, 48), color=(120, 40, 40), **exif) -> bytes:
    buf = io.BytesIO()
    kw = {"exif": exif_bytes(**exif)} if exif else {}
    Image.new("RGB", size, color).save(buf, "JPEG", **kw)
    return buf.getvalue()


def png(path: Path | str, size=(40, 30), mode="RGBA", color=(10, 200, 30, 128)) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if mode == "P":
        Image.new("RGB", size, color[:3]).convert("P").save(path, "PNG")
    else:
        Image.new(mode, size, color if mode == "RGBA" else color[:3]).save(path, "PNG")
    return path


def image(path: Path | str, fmt: str, size=(40, 30), color=(30, 60, 90)) -> Path:
    """GIF, WEBP, BMP… whatever Pillow can write."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, fmt)
    return path


def heic(path: Path | str, size=(64, 48), color=(200, 100, 50), **exif) -> Path:
    if not HEIC_WRITE:  # pragma: no cover
        raise RuntimeError("pillow_heif not installed")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    kw = {"exif": exif_bytes(**exif)} if exif else {}
    Image.new("RGB", size, color).save(path, "HEIF", **kw)
    return path


def corrupt(path: Path | str, data: bytes = b"\x00not really an image\xff" * 20) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


# ---------- video factory ----------

def video(path: Path | str, *, size="64x48", seconds=1, fps=10, vcodec="libx264",
          audio=False, rotate: int | None = None, creation_time: str | None = None,
          location: str | None = None, make: str | None = None, model: str | None = None,
          extra: tuple = (), dark_seconds: float = 0, dark_color: str = "black") -> Path:
    """A real video file made by ffmpeg (CPU encoders only, so it works on any
    machine). `dark_seconds` prepends frames of `dark_color` (black, or a dim
    grey such as 0x0c0c0c) to test the thumbnailer's seek-past-dark logic."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    inputs = []
    if dark_seconds:
        inputs += ["-f", "lavfi", "-i", f"color={dark_color}:size={size}:rate={fps}:duration={dark_seconds}"]
    inputs += ["-f", "lavfi", "-i", f"testsrc=duration={seconds}:size={size}:rate={fps}"]
    n_video_inputs = 2 if dark_seconds else 1
    if audio:
        inputs += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds + dark_seconds}"]
    cmd = ["ffmpeg", "-v", "error", "-y", *inputs]
    if dark_seconds:
        cmd += ["-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]", "-map", "[v]"]
    else:
        cmd += ["-map", "0:v"]
    if audio:
        cmd += ["-map", f"{n_video_inputs}:a", "-c:a", "aac"]
    cmd += ["-c:v", vcodec]
    if vcodec in ("libx264", "libx265"):
        cmd += ["-pix_fmt", "yuv420p"]
    if vcodec == "libx265":
        cmd += ["-tag:v", "hvc1", "-x265-params", "log-level=error"]
    meta = []
    if creation_time:
        meta += ["-metadata", f"creation_time={creation_time}"]
    if location:
        meta += ["-metadata", f"location={location}"]
    if make:
        meta += ["-metadata", f"make={make}"]
    if model:
        meta += ["-metadata", f"model={model}"]
    if make or model:
        # The mp4 muxer drops tags it has no atom for unless asked to keep them.
        meta += ["-movflags", "use_metadata_tags"]
    cmd += [*meta, *extra, str(path)]
    subprocess.run(cmd, check=True, capture_output=True)
    if rotate is not None:
        # Phones store portrait clips as landscape frames plus a display
        # matrix; ffmpeg 6 writes one when remuxing with -display_rotation.
        # (Its sign is counter-clockwise: 90 means "rotate 90° CCW to show".)
        tmp = path.with_name(path.stem + ".rot" + path.suffix)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-display_rotation", str(rotate), "-i", str(path),
                        "-c", "copy", str(tmp)], check=True, capture_output=True)
        tmp.replace(path)
    return path


def ffprobe(path: Path | str) -> dict:
    import json
    r = subprocess.run(["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format",
                        "-show_streams", str(path)], capture_output=True, text=True)
    return json.loads(r.stdout or "{}")


# ---------- database helpers ----------

def db_rows(db_path: Path, sql: str, args=()) -> list[dict]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]
    finally:
        conn.close()


def db_exec(db_path: Path, sql: str, args=()) -> int:
    conn = sqlite3.connect(db_path)
    try:
        n = conn.execute(sql, args).rowcount
        conn.commit()
        return n
    finally:
        conn.close()


def touch(path: Path | str, seconds_from_now: float = 100) -> None:
    """Change a file's mtime, the way an external editor or sync tool would."""
    t = time.time() + seconds_from_now
    os.utime(path, (t, t))


# ---------- a standard library for end-to-end tests ----------

def seed_standard_library(media) -> dict:
    """A small but realistic library: several years and months, a portrait
    phone photo stored with an EXIF rotation, GPS, a HEIC, videos, an
    undated file, and phone uploads. Returns the names by role."""
    jpeg(media / "Pixel 8/2024/06-Jun/beach.jpg", size=(96, 64), color=(30, 120, 200),
                 taken="2024:06:15 10:00:00", make="Google", model="Pixel 8", gps=(12.9716, 77.5946))
    jpeg(media / "Pixel 8/2024/06-Jun/sunset.jpg", size=(96, 64), color=(230, 120, 40),
                 taken="2024:06:15 19:30:00", make="Google", model="Pixel 8")
    jpeg(media / "Pixel 8/2023/12-Dec/party.jpg", size=(96, 64), color=(200, 40, 90),
                 taken="2023:12:31 23:00:00", make="Google", model="Pixel 8")
    jpeg(media / "Canon/2019/03-Mar/portrait.jpg", size=(96, 48), color=(90, 160, 60),
                 taken="2019:03:02 08:00:00", make="Canon", model="Canon EOS 5D", orientation=6)
    jpeg(media / "Scans/old-family.jpg", size=(80, 80), color=(120, 110, 100),
                 taken="1998:08:08 12:00:00")
    heic(media / "iPhone/2022/01-Jan/snow.heic", taken="2022:01:05 09:00:00",
                 make="Apple", model="iPhone 13")
    video(media / "Pixel 8/2024/06-Jun/waves.mp4", seconds=1, creation_time="2024-06-15T11:00:00Z")
    video(media / "Drone/2021/07-Jul/flight.mkv", seconds=1, vcodec="mpeg4",
                  creation_time="2021-07-04T12:00:00Z")
    jpeg(media / "uploads/2026-01-01/IMG_0001.jpg", color=(10, 10, 10), taken="2026:01:01 10:00:00")
    return {
        "dated_photos": ["beach.jpg", "sunset.jpg", "party.jpg", "portrait.jpg", "old-family.jpg", "snow.heic"],
        "videos": ["waves.mp4", "flight.mkv"],
        "uploads": ["IMG_0001.jpg"],
    }


# ---------- a stand-in CLIP model ----------

class FakeClipTokenizer:
    """Maps a query (or "a photo of <label>") to a fixed vector."""

    def __init__(self, vectors: dict, default):
        self.vectors, self.default = vectors, default

    def __call__(self, texts):
        import torch
        return torch.tensor([self.vectors.get(t.replace("a photo of ", ""), self.default) for t in texts],
                            dtype=torch.float32)


class FakeClipModel:
    def encode_text(self, t):
        return t


def install_fake_clip(chitra, monkeypatch, ids, embs, vectors=None, default=None):
    """Put a loaded CLIP index in place: `embs` rows belong to `ids`."""
    import numpy as np
    embs = np.asarray(embs, dtype=np.float32)
    embs = embs / np.linalg.norm(embs, axis=1, keepdims=True)
    dim = embs.shape[1]
    monkeypatch.setattr(chitra, "_clip_state", {
        "model": FakeClipModel(), "tok": FakeClipTokenizer(vectors or {}, default or [1.0] * dim),
        "embs": embs, "ids": list(ids), "device": "cpu"})
