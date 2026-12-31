"""Photo/video server. Scans a media root, indexes files in SQLite,
generates JPEG thumbnails on demand, streams originals + range-served video."""

from __future__ import annotations

import calendar
import datetime
import functools
import hashlib
import struct
import io
from html import escape
import json
import mimetypes
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Iterator

try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent / ".env")
except ImportError:
    pass

import google_photos
import gpu

from flask import (
    redirect,
    Flask,
    Response,
    abort,
    g,
    jsonify,
    request,
    send_file,
    send_from_directory,
)
from PIL import Image, ImageOps

try:
    import pillow_heif

    pillow_heif.register_heif_opener()
    HEIC_OK = True
except Exception:
    HEIC_OK = False


# ---------- Config ----------

MEDIA_ROOT = Path(
    os.environ.get(
        "PHOTO_ROOT", "/media/ina/6f947802-92c2-49d4-b05f-8bf122b0b5a7/photos"
    )
).resolve()

APP_DIR = Path(__file__).resolve().parent
CACHE_DIR = Path(os.environ.get("CACHE_DIR", APP_DIR / "cache"))
THUMB_DIR = CACHE_DIR / "thumbs"
PREVIEW_DIR = CACHE_DIR / "previews"
DB_PATH = CACHE_DIR / "index.db"

CACHE_DIR.mkdir(parents=True, exist_ok=True)
THUMB_DIR.mkdir(exist_ok=True)
PREVIEW_DIR.mkdir(exist_ok=True)

# CHITRA_READONLY=1 serves the library for browsing only: every mutating
# endpoint (upload, trash, delete, edit, tagging) returns 403. Rescan stays
# allowed so a growing library can be re-indexed.
READ_ONLY = os.environ.get("CHITRA_READONLY", "0").lower() in ("1", "true", "yes")

PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif", ".bmp"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".3gp"}
ALL_EXTS = PHOTO_EXTS | VIDEO_EXTS

THUMB_SIZE = 480  # px max edge of the default grid thumbnail
# Every size a client may ask for with ?w=. 32 is the ~1 KB placeholder tier
# shown while a tile's real thumb is still on its way; 160 covers small
# cards; 1024 is for large desktop tiles on high-DPI screens. Requests snap
# up to the next size, so only these files ever exist in the cache.
THUMB_SIZES = (32, 160, THUMB_SIZE, 1024)
# Viewer-sized JPEG: fits any screen, so the viewer never has to download
# and decode a 12 MP original (or transcode a HEIC) just to look at it.
PREVIEW_SIZE = 2048


# ---------- DB ----------


def _fold(s):
    return s.casefold() if isinstance(s, str) else s


def db() -> sqlite3.Connection:
    if "db" not in g:
        conn = sqlite3.connect(DB_PATH, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000;")
        conn.create_function("fold", 1, _fold, deterministic=True)
        g.db = conn
    return g.db


def _add_column_if_missing(conn: sqlite3.Connection, table: str, col_def: str) -> bool:
    """True when the column was added now."""
    col_name = col_def.split()[0]
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    if any(r[1] == col_name for r in rows):
        return False
    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_def}")
    return True


def init_db() -> None:
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    # WAL is stored in the file, so set it once here, before anything else
    # connects: left to the per-request db(), the first requests on a new
    # index race to switch it and the losers fail with "database is locked".
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=30000;")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS media (
            id TEXT PRIMARY KEY,
            path TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            kind TEXT NOT NULL,            -- 'photo' | 'video'
            ext TEXT NOT NULL,
            mime TEXT,
            size INTEGER,
            mtime REAL,
            taken_at REAL,                  -- best-effort epoch seconds
            width INTEGER,
            height INTEGER,
            album TEXT                      -- top-level subdir under MEDIA_ROOT
        );
        CREATE INDEX IF NOT EXISTS idx_media_taken ON media(taken_at DESC);
        CREATE INDEX IF NOT EXISTS idx_media_kind ON media(kind);
        CREATE INDEX IF NOT EXISTS idx_media_album ON media(album);

        CREATE TABLE IF NOT EXISTS favorites (
            media_id TEXT PRIMARY KEY,
            created_at REAL NOT NULL,
            FOREIGN KEY (media_id) REFERENCES media(id)
        );

        CREATE TABLE IF NOT EXISTS persons (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL
        );
        CREATE TABLE IF NOT EXISTS person_media (
            person_id INTEGER NOT NULL,
            media_id TEXT NOT NULL,
            PRIMARY KEY (person_id, media_id),
            FOREIGN KEY (person_id) REFERENCES persons(id),
            FOREIGN KEY (media_id) REFERENCES media(id)
        );

        -- Manual albums: a named set of media ids, independent of folders.
        CREATE TABLE IF NOT EXISTS albums (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            cover_id TEXT,
            share_token TEXT,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS album_media (
            album_id INTEGER NOT NULL,
            media_id TEXT NOT NULL,
            added_at REAL NOT NULL,
            PRIMARY KEY (album_id, media_id)
        );
        CREATE INDEX IF NOT EXISTS idx_album_media_media ON album_media(media_id);
        CREATE INDEX IF NOT EXISTS idx_albums_share ON albums(share_token);

        -- Accounts. While this table is empty the server is open, as it
        -- always was; the first user created becomes admin and from then
        -- on every /api call needs a login.
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'member',   -- 'admin' | 'member'
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            created_at REAL NOT NULL,
            last_seen REAL NOT NULL,
            unlocked_until REAL NOT NULL DEFAULT 0,  -- Locked folder open until
            device TEXT
        );

        CREATE TABLE IF NOT EXISTS scan_state (
            key TEXT PRIMARY KEY,
            value TEXT
        );

        -- Ids come from paths, so a new file at a deleted file's path gets
        -- the deleted item's id. Clients cache renditions for a year under
        -- ?v=<edit_version>; the id's next edit_version is kept here so the
        -- new file never reuses a URL a client already cached.
        CREATE TABLE IF NOT EXISTS retired_ids (
            id TEXT PRIMARY KEY,
            edit_version INTEGER NOT NULL
        );

        -- What the user did to items whose file was gone at the last scan.
        -- A disk or folder can come back: the same file at the same path
        -- must not return unlocked, out of the trash or out of its albums.
        CREATE TABLE IF NOT EXISTS absent_media (
            id TEXT PRIMARY KEY,
            path TEXT NOT NULL,
            size INTEGER,
            content_hash TEXT,
            state TEXT NOT NULL,           -- JSON: _KEPT_COLS of the media row
            albums TEXT NOT NULL           -- JSON: [[album_id, added_at], ...]
        );
        CREATE INDEX IF NOT EXISTS idx_absent_path ON absent_media(path);
        """
    )
    # Idempotent migrations
    _add_column_if_missing(conn, "media", "trashed_at REAL")
    _add_column_if_missing(conn, "media", "archived INTEGER NOT NULL DEFAULT 0")
    _add_column_if_missing(conn, "media", "lat REAL")
    _add_column_if_missing(conn, "media", "lng REAL")
    _add_column_if_missing(conn, "media", "share_token TEXT")
    _add_column_if_missing(conn, "media", "edit_version INTEGER NOT NULL DEFAULT 0")
    _add_column_if_missing(conn, "media", "camera_make TEXT")
    _add_column_if_missing(conn, "media", "camera_model TEXT")
    # When the row first entered the index (upload or scan). Drives the
    # "Recently uploaded" view; taken_at says when it was shot, not added.
    _add_column_if_missing(conn, "media", "added_at REAL")
    # Quick content hash (see quick_hash): exact-copy detection that does not
    # depend on the file name. NULL until the backfill thread gets to a row.
    _add_column_if_missing(conn, "media", "content_hash TEXT")
    # quick_hash of the file as the last edit left it. The backup in
    # cache/originals belongs to this photo only while the file still has it.
    if _add_column_if_missing(conn, "media", "edited_hash TEXT"):
        conn.execute("UPDATE media SET edited_hash = content_hash WHERE edit_version > 0")
    # Video stream facts (ffprobe at index time): what /play needs to decide
    # whether a client can take the original or should get the transcode.
    _add_column_if_missing(conn, "media", "codec TEXT")
    _add_column_if_missing(conn, "media", "bitrate INTEGER")
    # Where an upload came from: the phone (its device name) and the folder
    # on it (Camera, WhatsApp Images, Screenshots...). Lets uploads be
    # browsed as phone folders and a downloaded image with no camera EXIF be
    # attributed to the phone it lives on.
    _add_column_if_missing(conn, "media", "source_device TEXT")
    _add_column_if_missing(conn, "media", "source_folder TEXT")
    # 1 for anything that arrived through /api/upload, wherever it was filed.
    # Uploads with a known camera (or phone) are filed into the library's
    # "<Make Model>/<YYYY>/<MM-Mon>" scheme like everything else; the
    # "Recently uploaded" feed is this flag ordered by added_at.
    _add_column_if_missing(conn, "media", "uploaded INTEGER NOT NULL DEFAULT 0")
    # Locked folder: an item private to one user is left out of every
    # listing and served only to that user while their session is unlocked.
    _add_column_if_missing(conn, "media", "private_to INTEGER")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_media_private ON media(private_to)")
    _add_column_if_missing(conn, "albums", "private_to INTEGER")
    conn.execute("UPDATE media SET uploaded = 1 WHERE uploaded = 0 AND (album = 'uploads' OR source_device IS NOT NULL)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_media_uploaded ON media(uploaded, trashed_at, added_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_media_source ON media(uploaded, source_folder)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_media_hash ON media(content_hash)")
    conn.execute("UPDATE media SET added_at = mtime WHERE added_at IS NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_media_share ON media(share_token)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_media_latlng ON media(lat, lng)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_media_camera ON media(camera_model)")
    # Upload de-duplication looks rows up by (name, size); without this the
    # phone's 200-entry pre-flight check was 200 full-table scans (~10 s).
    conn.execute("CREATE INDEX IF NOT EXISTS idx_media_name_size ON media(name, size)")
    # Browse indexes: every feed filters on (trashed_at, archived) and then
    # orders by capture date (dated views), file date (undated views) or
    # added_at (recent uploads). Each is a prefix walk with no sort step, so
    # a page costs ~1 ms instead of a 40k-row scan + temp b-tree sort.
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_media_dated "
        "ON media(trashed_at, archived, taken_at DESC, album)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_media_mtime "
        "ON media(trashed_at, archived, mtime DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_media_added "
        "ON media(album, trashed_at, added_at DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_media_undated "
        "ON media(trashed_at, archived, taken_at, kind, mtime DESC)"
    )
    google_photos.init_schema(conn)
    # clip_embedding belongs to clip_indexer.py and may not exist yet; once it
    # does, a partial index turns /api/health's "how many are CLIP-indexed"
    # from a scan over 40k BLOB rows into a count over a tiny index.
    cols = {r[1] for r in conn.execute("PRAGMA table_info(media)")}
    if "clip_embedding" in cols:
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_media_clip ON media(id) "
            "WHERE clip_embedding IS NOT NULL AND length(clip_embedding) > 0"
        )
    conn.commit()
    conn.close()


# ---------- Indexing ----------


def make_id(path: Path) -> str:
    return hashlib.sha1(str(path).encode("utf-8")).hexdigest()[:16]


def free_id(conn: sqlite3.Connection, path: Path, taken=()) -> str:
    """The id for a file at `path`: the one its row has, else make_id(path),
    unless another photo has that id: one that moved away from this path, one
    that may come back (absent_media), or one in `taken`."""
    r = conn.execute("SELECT id FROM media WHERE path = ?", (str(path),)).fetchone()
    if r:
        return r[0]
    mid, n = make_id(path), 0
    while mid in taken or conn.execute(
            "SELECT 1 FROM media WHERE id = ? UNION ALL SELECT 1 FROM absent_media WHERE id = ?",
            (mid, mid)).fetchone():
        n += 1
        mid = make_id(Path(f"{path}#{n}"))
    return mid


def classify(ext: str) -> str | None:
    ext = ext.lower()
    if ext in PHOTO_EXTS:
        return "photo"
    if ext in VIDEO_EXTS:
        return "video"
    return None


def _dms_to_dd(dms, ref) -> float | None:
    """Convert EXIF GPS DMS (degrees, minutes, seconds) tuple to decimal degrees."""
    try:
        d = float(dms[0])
        m = float(dms[1])
        s = float(dms[2])
        dd = d + m / 60.0 + s / 3600.0
        if ref in ("S", "W"):
            dd = -dd
        return dd
    except Exception:
        return None


def _clean_exif_str(v) -> str | None:
    """Normalize an EXIF string tag: bytes->str, trim, drop NULs/empties."""
    if v is None:
        return None
    if isinstance(v, bytes):
        v = v.decode("utf-8", "ignore")
    v = str(v).replace("\x00", "").strip()
    return v or None


# Content hash used for de-duplication on upload and scan. Not a full-file
# digest: SHA-256 of the byte size, the first 256 KiB and the last 64 KiB.
# That is enough to tell exact copies from everything else (two different
# photos never share size plus their first quarter megabyte, which covers
# the EXIF block, the embedded thumbnail and the start of the image data),
# and it is what lets a phone pre-flight a 4,500-file camera roll inside
# the ten minutes Android gives a background job. The Android client
# computes the identical value (data/ContentHash.kt). HASH_SCHEME changes
# whenever these parameters do; stored hashes from another scheme are
# recomputed by the backfill thread.
HASH_HEAD = 256 << 10
HASH_TAIL = 64 << 10
HASH_SCHEME = "v2:256k+64k"


def quick_hash(f, size: int) -> str:
    """f is a seekable binary stream; its position is restored afterwards."""
    pos = f.tell()
    h = hashlib.sha256()
    h.update(struct.pack(">Q", size))
    f.seek(0)
    h.update(f.read(HASH_HEAD))
    if size > HASH_HEAD:
        f.seek(max(HASH_HEAD, size - HASH_TAIL))
        h.update(f.read(HASH_TAIL))
    f.seek(pos)
    return h.hexdigest()


def quick_hash_file(path: Path) -> str | None:
    try:
        with path.open("rb") as f:
            return quick_hash(f, path.stat().st_size)
    except OSError:
        return None


_ISO_DT = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(Z|[+-]\d{2}:?\d{2})?$")
_XMP_DATE = re.compile(
    rb"(?:exif:DateTimeOriginal|photoshop:DateCreated|xmp:CreateDate|exif:DateTimeDigitized)"
    rb"""\s*(?:=\s*["']|>)\s*([0-9]{4}[-:][0-9]{2}[-:][0-9]{2}[T ][0-9:.]{8,12}(?:Z|[+-][0-9]{2}:?[0-9]{2})?)""")


def parse_exif_datetime(value) -> float | None:
    """Epoch seconds from the date strings found in photos: the EXIF form
    "2014:10:10 21:15:25", the same with dashes, and ISO 8601 with an
    optional zone ("2014-10-10T21:15:25-07:00", as Photoshop and XMP write
    it). A zoned value is converted exactly; a naive one is local time, like
    the camera clock it came from. The unset-clock "0000:00:00 00:00:00"
    and anything else unparseable give None."""
    if value is None:
        return None
    s = str(value).strip().strip("\x00")
    if not s or s.startswith("0000"):
        return None
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y:%m:%d %H:%M", "%Y-%m-%d %H:%M"):
        try:
            return time.mktime(time.strptime(s[:19], fmt))
        except ValueError:
            pass
    m = _ISO_DT.match(s)
    if not m:
        return None
    y, mo, d, h, mi, sec, zone = m.groups()
    try:
        naive = datetime.datetime(int(y), int(mo), int(d), int(h), int(mi), int(sec))
    except ValueError:
        return None
    if not zone:
        return time.mktime(naive.timetuple())
    if zone == "Z":
        offset = 0
    else:
        sign = 1 if zone[0] == "+" else -1
        digits = zone[1:].replace(":", "")
        offset = sign * (int(digits[:2]) * 3600 + int(digits[2:]) * 60)
    return calendar.timegm(naive.timetuple()) - offset


def _xmp_taken_at(path: Path) -> float | None:
    """Files exported by editors often carry the capture date only in the
    XMP packet (APP1), not in EXIF; recovered files especially."""
    try:
        with path.open("rb") as f:
            head = f.read(512 * 1024)
    except OSError:
        return None
    if b"<x:xmpmeta" not in head and b"x:xmpmeta" not in head:
        return None
    for m in _XMP_DATE.finditer(head):
        ts = parse_exif_datetime(m.group(1).decode("ascii", "replace"))
        if ts:
            return ts
    return None


def extract_exif(path: Path, kind: str, mtime_fallback: bool = True) -> dict:
    """Returns {taken_at, lat, lng, make, model}, all optional. With
    `mtime_fallback` off, `taken_at` is only ever a real capture date."""
    out: dict = {}
    if kind == "photo":
        try:
            with Image.open(path) as im:
                exif = im.getexif()
                # DateTimeOriginal (36867) lives in the Exif sub-IFD, not the
                # top-level directory; fall back to top-level DateTime (306).
                try:
                    sub = exif.get_ifd(34665)
                except Exception:
                    sub = {}
                for dt in (sub.get(36867), sub.get(36868), exif.get(36867), exif.get(306)):
                    ts = parse_exif_datetime(dt)
                    if ts:
                        out["taken_at"] = ts
                        break
                make = _clean_exif_str(exif.get(271))   # Make, e.g. "Apple", "Canon"
                model = _clean_exif_str(exif.get(272))  # Model, e.g. "iPhone 14 Pro"
                if make:
                    out["make"] = make
                if model:
                    out["model"] = model
                gps_ifd = exif.get_ifd(34853) if hasattr(exif, "get_ifd") else None
                if gps_ifd:
                    # tag IDs: 1=LatRef, 2=Lat, 3=LngRef, 4=Lng
                    lat = _dms_to_dd(gps_ifd.get(2), gps_ifd.get(1))
                    lng = _dms_to_dd(gps_ifd.get(4), gps_ifd.get(3))
                    if lat is not None and lng is not None:
                        out["lat"] = lat
                        out["lng"] = lng
        except Exception:
            pass
        if "taken_at" not in out:
            xmp = _xmp_taken_at(path)
            if xmp:
                out["taken_at"] = xmp
    elif kind == "video":
        out.update(_video_meta(path))
    if "taken_at" not in out and mtime_fallback:
        try:
            out["taken_at"] = path.stat().st_mtime
        except OSError:
            pass
    return out


def _fmt_shutter(t: float) -> str:
    if t <= 0:
        return ""
    if t < 1:
        return f"1/{round(1 / t)} s"
    return f"{t:g} s"


def _exposure_info(path: Path) -> dict:
    """ISO, aperture, shutter, focal length, lens, bias and flash from the
    Exif sub-IFD, read on demand for the info panel (a header read, not
    indexed: it is one file open per panel, and works for every existing row
    without a rescan). Values are display strings; missing tags are absent."""
    out: dict = {}
    try:
        with Image.open(path) as im:
            exif = im.getexif()
            try:
                sub = exif.get_ifd(34665)
            except Exception:
                sub = {}
    except Exception:
        return out

    def num(tag):
        v = sub.get(tag)
        if isinstance(v, (tuple, list)):
            v = v[0] if v else None
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    iso = num(34855)
    if iso:
        out["iso"] = f"ISO {int(iso)}"
    f = num(33437)
    if f:
        out["aperture"] = f"f/{f:g}"
    t = num(33434)
    if t:
        out["shutter"] = _fmt_shutter(t)
    fl = num(37386)
    if fl:
        fl35 = num(41989)
        out["focal_length"] = f"{fl:g} mm" + (
            f" ({int(fl35)} mm equiv.)" if fl35 and abs(fl35 - fl) >= 1 else "")
    lens = _clean_exif_str(sub.get(42036))
    if lens:
        out["lens"] = lens
    bias = num(37380)
    if bias:
        out["exposure_bias"] = f"{bias:+g} EV"
    flash = num(37385)
    if flash is not None:
        out["flash"] = "Fired" if int(flash) & 1 else "Did not fire"
    return out


def _video_info(path: Path) -> dict:
    """Duration, codec/resolution and frame rate for the info panel (ffprobe)."""
    out: dict = {}
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json",
             "-show_format", "-show_streams", str(path)],
            capture_output=True, text=True, timeout=15)
        j = json.loads(r.stdout or "{}")
    except Exception:
        return out
    try:
        dur = float(j.get("format", {}).get("duration") or 0)
        if dur > 0:
            m, s = divmod(int(round(dur)), 60)
            h, m = divmod(m, 60)
            out["duration"] = f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
        br = float(j.get("format", {}).get("bit_rate") or 0)
        if br > 0:
            out["bitrate"] = f"{br / 1e6:.1f} Mbit/s"
    except (TypeError, ValueError):
        pass
    for s in j.get("streams", []):
        if s.get("codec_type") == "video":
            codec = s.get("codec_name", "")
            w, h = s.get("width"), s.get("height")
            if codec:
                out["codec"] = codec.upper() + (f" · {w} × {h}" if w and h else "")
            fps = s.get("avg_frame_rate") or s.get("r_frame_rate") or ""
            try:
                n, d = fps.split("/")
                if float(d) > 0:
                    out["frame_rate"] = f"{float(n) / float(d):.4g} fps"
            except (ValueError, AttributeError):
                pass
            break
    return out


def _video_meta(path: Path) -> dict:
    """Date / camera / GPS from a video container (ffprobe)."""
    out: dict = {}
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json",
             "-show_format", "-show_streams", str(path)],
            capture_output=True, text=True, timeout=15)
        j = json.loads(r.stdout or "{}")
    except Exception:
        return out
    tags = dict(j.get("format", {}).get("tags", {}))
    for s in j.get("streams", []):
        tags.update(s.get("tags") or {})
    make = _clean_exif_str(tags.get("com.apple.quicktime.make") or tags.get("make"))
    model = _clean_exif_str(tags.get("com.apple.quicktime.model") or tags.get("model"))
    if make:
        out["make"] = make
    if model:
        out["model"] = model
    for s in j.get("streams", []):
        if s.get("codec_type") == "video":
            out["codec"] = s.get("codec_name")
            # Rotated phone clips carry the rotation as metadata; report the
            # displayed orientation so a portrait video is portrait.
            w, h = s.get("width"), s.get("height")
            rot = 0
            for sd in s.get("side_data_list") or []:
                if "rotation" in sd:
                    rot = int(sd["rotation"])
            if w and h:
                out["width"], out["height"] = (h, w) if rot % 180 else (w, h)
            break
    try:
        br = int(float(j.get("format", {}).get("bit_rate") or 0))
        if br > 0:
            out["bitrate"] = br
    except (TypeError, ValueError):
        pass
    # Apple's key is local time with its UTC offset ("2024-06-15T10:00:00+0530");
    # creation_time is UTC ("...Z", or no zone at all).
    dt = tags.get("com.apple.quicktime.creationdate") or tags.get("creation_time")
    if dt:
        m = re.match(r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})(?:\.\d+)?\s*(Z|[+-]\d{2}:?\d{2})?",
                     str(dt))
        if m and 1980 <= int(m.group(1)) <= 2035:
            ts = calendar.timegm(tuple(int(x) for x in m.groups()[:6]) + (0, 0, 0))
            off = m.group(7)
            if off and off != "Z":
                ts -= (1 if off[0] == "+" else -1) * (int(off[1:3]) * 3600 + int(off[-2:]) * 60)
            out["taken_at"] = ts
    loc = tags.get("com.apple.quicktime.location.ISO6709") or tags.get("location")
    if loc:
        m = re.match(r"([+-]\d+\.?\d*)([+-]\d+\.?\d*)", str(loc))
        if m:
            out["lat"], out["lng"] = float(m.group(1)), float(m.group(2))
    return out


def extract_taken_at(path: Path, kind: str) -> float | None:
    """Back-compat shim for callers that just want the timestamp."""
    return extract_exif(path, kind).get("taken_at")


_scan_lock = threading.Lock()
_scan_state = {"running": False, "scanned": 0, "total_seen": 0, "started_at": 0.0}


# Columns that say what the user did to an item, or where it came from, and
# that a scan cannot read from the file.
_KEPT_COLS = ("private_to", "trashed_at", "archived", "share_token", "edited_hash",
              "source_device", "source_folder", "uploaded", "added_at", "camera_make", "camera_model")


def _remember_absent(conn: sqlite3.Connection, r: sqlite3.Row) -> None:
    """Keep the state of an item whose file is gone for when it comes back."""
    albums = [list(a) for a in conn.execute(
        "SELECT album_id, added_at FROM album_media WHERE media_id = ?", (r["id"],))]
    conn.execute("DELETE FROM absent_media WHERE path = ? AND content_hash = ?", (r["path"], r["content_hash"]))
    conn.execute("INSERT OR REPLACE INTO absent_media (id, path, size, content_hash, state, albums) VALUES (?,?,?,?,?,?)",
                 (r["id"], r["path"], r["size"], r["content_hash"],
                  json.dumps({c: r[c] for c in _KEPT_COLS}), json.dumps(albums)))


def _claim_path(conn: sqlite3.Connection, path: Path) -> None:
    """Begin a write transaction to put a file at `path`, which is free on
    disk. A row still there has lost its file (deleted, or the disk is away):
    it is remembered like a pruned one, so its state is neither lost nor
    given to the new file. A scan cannot index the file before the commit."""
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    old = conn.execute(f"SELECT id, path, size, content_hash, edit_version, {', '.join(_KEPT_COLS)} "
                       "FROM media WHERE path = ?", (str(path),)).fetchone()
    if old:
        _remember_absent(conn, old)
        conn.execute("INSERT OR REPLACE INTO retired_ids (id, edit_version) VALUES (?, ?)",
                     (old["id"], old["edit_version"] + 1))
        conn.execute("DELETE FROM album_media WHERE media_id = ?", (old["id"],))
        conn.execute("DELETE FROM media WHERE id = ?", (old["id"],))
        invalidate_thumbs(old["id"])


def _relocate(conn: sqlite3.Connection, mid: str, src: Path, dest: Path, album: str,
              uploaded: bool = False) -> None:
    """Move an item's file and record it, or do neither."""
    _claim_path(conn, dest)
    moved = False
    try:
        src.rename(dest)
        moved = True
        conn.execute("UPDATE media SET path = ?, album = ?, uploaded = MAX(uploaded, ?) WHERE id = ?",
                     (str(dest), album, int(uploaded), mid))
        conn.commit()
    except (OSError, sqlite3.Error):
        conn.rollback()
        if moved:
            dest.rename(src)
        raise


def _lock_absent(conn: sqlite3.Connection, owner: int, belongs) -> None:
    """Locking an album also locks its members whose files are away."""
    for a in conn.execute("SELECT id, path, state, albums FROM absent_media").fetchall():
        state = json.loads(a["state"])
        if state.get("private_to") is None and belongs(a, state):
            conn.execute("UPDATE absent_media SET state = ? WHERE id = ?",
                         (json.dumps({**state, "private_to": owner, "share_token": None}), a["id"]))


def _absent_match(absent, chash: str | None, size: int):
    """The one of the absent items of a path whose file this is. A hash that
    was never read (NULL, or "-" from the hash backfill) says nothing: the
    size decides then."""
    unknown = (None, "", "-")
    for a in absent:
        if a["content_hash"] not in unknown and a["content_hash"] == chash:
            return a
    for a in absent:
        if a["content_hash"] in unknown and a["size"] == size:
            return a
    return None


def _restore_absent(conn: sqlite3.Connection, a: sqlite3.Row, mid: str, onto_live_row: bool = False) -> None:
    """The file of absent item `a` is back, indexed as `mid`. A row that was
    there already (the path was uploaded to meanwhile) stays out of the trash
    and keeps its own provenance."""
    state = json.loads(a["state"])
    owner = state.pop("private_to", None)
    if onto_live_row:
        live = conn.execute("SELECT archived, share_token FROM media WHERE id = ?", (mid,)).fetchone()
        state = {"archived": live["archived"] or state.get("archived") or 0,
                 "share_token": live["share_token"] or state.get("share_token"),
                 "edited_hash": state.get("edited_hash")}
    elif state.get("trashed_at") is not None:
        state["trashed_at"] = time.time()    # its 60 days start again: the purge must not take it at once
    conn.execute(f"UPDATE media SET {', '.join(c + ' = ?' for c in state)} WHERE id = ?", (*state.values(), mid))
    if owner is not None:
        conn.execute("UPDATE media SET private_to = ?, share_token = NULL WHERE id = ?", (owner, mid))
    conn.executemany("INSERT OR IGNORE INTO album_media (album_id, media_id, added_at) "
                     "SELECT id, ?, ? FROM albums WHERE id = ?",
                     [(mid, added, aid) for aid, added in json.loads(a["albums"])])
    if mid != a["id"]:
        for table in ("favorites", "person_media"):
            conn.execute(f"UPDATE OR IGNORE {table} SET media_id = ? WHERE media_id = ?", (mid, a["id"]))
    conn.execute("DELETE FROM absent_media WHERE id = ?", (a["id"],))


def scan_once() -> None:
    if not MEDIA_ROOT.exists():
        print(f"[scan] media root does not exist: {MEDIA_ROOT}")
        return
    with _scan_lock:
        if _scan_state["running"]:
            return
        _scan_state.update(
            {"running": True, "scanned": 0, "total_seen": 0, "started_at": time.time()}
        )

    print(f"[scan] starting at {MEDIA_ROOT}")
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000;")
    cur = conn.cursor()

    try:
        # Build set of known paths so we can skip unchanged & detect deletes
        cur.execute("SELECT path, mtime FROM media")
        known: dict[str, float] = {r["path"]: r["mtime"] for r in cur.fetchall()}
        seen: set[str] = set()
        links_out = 0
        # Photos that were gone at an earlier scan, newest first for each path.
        absent: dict[str, list] = {}
        for r in cur.execute("SELECT * FROM absent_media ORDER BY rowid DESC"):
            absent.setdefault(r["path"], []).append(r)
        unreadable: list[str] = []

        def walk_error(e: OSError) -> None:
            if not isinstance(e, FileNotFoundError) or e.filename == str(MEDIA_ROOT):
                print(f"[scan] cannot read {e.filename}: {e}; keeping what is indexed there")
                unreadable.append(str(e.filename).rstrip(os.sep) + os.sep)

        inserted = 0
        updated = 0
        batch: list[tuple] = []
        BATCH_SIZE = 200

        def flush():
            nonlocal batch
            if not batch:
                return
            # Ids are given here, under the write lock: an upload may have
            # indexed a file since the walk saw it, and a move taken it away.
            conn.execute("BEGIN IMMEDIATE")
            rows, back, used = [], [], set()
            for row in batch:
                path, size, chash = row[1], row[6], row[16]
                had = conn.execute("SELECT id, content_hash FROM media WHERE path = ?", (path,)).fetchone()
                if not had and not os.path.exists(path):
                    continue
                was = other = None
                if path in absent:       # read again: a lock or an account may have changed
                    now = conn.execute("SELECT * FROM absent_media WHERE path = ? ORDER BY rowid DESC", (path,)).fetchall()
                    was = _absent_match(now, chash, size)
                    if had and had["content_hash"] == chash:
                        was = None       # only its mtime changed: the user's row stands
                    if not had and was is None:
                        other = next((o for o in (json.loads(a["state"]).get("private_to") for a in now) if o is not None), None)
                if had:
                    mid = had["id"]
                elif (was is not None and was["id"] not in used
                      and not conn.execute("SELECT 1 FROM media WHERE id = ?", (was["id"],)).fetchone()):
                    mid = was["id"]
                else:
                    mid = free_id(conn, Path(path), used)
                used.add(mid)
                rows.append((mid, *row[1:-1], mid))
                if was is not None or other is not None:
                    back.append((was, mid, had is not None, other))
            batch = rows
            # An upsert, not INSERT OR REPLACE: REPLACE deletes the row first,
            # and with it everything the user did to the item (trash, archive,
            # Locked folder, share link, edit_version). Only what is read from
            # the file is refreshed; an upload keeps its provenance and the
            # phone it was attributed to when its EXIF names no camera.
            cur.executemany(
                """INSERT INTO media
                   (id, path, name, kind, ext, mime, size, mtime, taken_at, width, height, album, lat, lng,
                    camera_make, camera_model, content_hash, codec, bitrate, uploaded, added_at, edit_version)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,
                           COALESCE((SELECT edit_version FROM retired_ids WHERE id = ?), 0))
                   ON CONFLICT(path) DO UPDATE SET
                    name = excluded.name,
                    kind = excluded.kind,
                    ext = excluded.ext,
                    mime = excluded.mime,
                    size = excluded.size,
                    mtime = excluded.mtime,
                    taken_at = excluded.taken_at,
                    width = excluded.width,
                    height = excluded.height,
                    album = excluded.album,
                    lat = excluded.lat,
                    lng = excluded.lng,
                    camera_make = CASE WHEN media.uploaded = 1 AND excluded.camera_make IS NULL
                                        AND excluded.camera_model IS NULL
                                       THEN media.camera_make ELSE excluded.camera_make END,
                    camera_model = CASE WHEN media.uploaded = 1 AND excluded.camera_make IS NULL
                                         AND excluded.camera_model IS NULL
                                        THEN media.camera_model ELSE excluded.camera_model END,
                    content_hash = excluded.content_hash,
                    codec = excluded.codec,
                    bitrate = excluded.bitrate,
                    uploaded = MAX(media.uploaded, excluded.uploaded),
                    edit_version = media.edit_version + 1""",
                batch,
            )
            # New and changed files alike: their cached renditions are of
            # something else now (the old content, or a deleted file whose
            # path, and so id, this one took).
            ids = [row[0] for row in batch]
            cur.executemany("DELETE FROM retired_ids WHERE id = ?", [(i,) for i in ids])
            for was, i, live, other in back:     # before the commit: never public in between
                if was is not None:
                    _restore_absent(conn, was, i, onto_live_row=live)
                else:                    # a locked photo that changed while it was away
                    conn.execute("UPDATE media SET private_to = ? WHERE id = ?", (other, i))
            conn.commit()
            for i in ids:
                invalidate_thumbs(i)
            batch = []

        for root, dirs, files in os.walk(MEDIA_ROOT, onerror=walk_error):
            # Skip hidden / system folders
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for fname in files:
                if fname.startswith(".") or fname.startswith("._"):
                    continue
                ext = Path(fname).suffix.lower()
                kind = classify(ext)
                if not kind:
                    continue
                full = Path(root) / fname
                if full.is_symlink() and _library_file(full) is None:
                    links_out += 1        # a link out of the library (REQ-SEC-001)
                    continue
                try:
                    st = full.stat()
                except FileNotFoundError:
                    continue
                except OSError:
                    seen.add(str(full))   # there, but unreadable right now
                    continue
                spath = str(full)
                seen.add(spath)
                _scan_state["total_seen"] += 1
                if spath in known and abs(known[spath] - st.st_mtime) < 1e-6:
                    _scan_state["scanned"] += 1
                    continue
                chash = quick_hash_file(full)
                if chash is None and spath in absent:
                    # Whether this is the (maybe locked) photo that was here
                    # cannot be told yet. A later scan will.
                    print(f"[scan] cannot read {spath}; leaving it for the next scan")
                    continue
                mime = mimetypes.guess_type(fname)[0]
                rel = full.relative_to(MEDIA_ROOT)
                album = rel.parts[0] if len(rel.parts) > 1 else "_root"
                exif = extract_exif(full, kind)
                taken = exif.get("taken_at")
                lat = exif.get("lat")
                lng = exif.get("lng")
                cam_make = exif.get("make")
                cam_model = exif.get("model")
                width = height = None
                if kind == "photo":
                    try:
                        with Image.open(full) as im:
                            width, height = im.size
                    except Exception:
                        pass
                else:
                    width, height = exif.get("width"), exif.get("height")
                batch.append(
                    (
                        None,               # the id: see flush()
                        spath,
                        fname,
                        kind,
                        ext,
                        mime,
                        st.st_size,
                        st.st_mtime,
                        taken,
                        width,
                        height,
                        album,
                        lat,
                        lng,
                        cam_make,
                        cam_model,
                        chash,
                        exif.get("codec"),
                        exif.get("bitrate"),
                        1 if album == "uploads" else 0,
                        time.time(),        # added_at, for new rows only
                        None,               # the id again, for its next edit_version
                    )
                )
                _scan_state["scanned"] += 1
                if spath in known:
                    updated += 1
                else:
                    inserted += 1
                if len(batch) >= BATCH_SIZE:
                    flush()
        flush()

        # Prune deletes
        deletes = [p for p in known.keys() if p not in seen and not p.startswith(tuple(unreadable))]
        if known and not seen and not links_out:
            # An unmounted disk leaves an empty mount point behind. Pruning
            # would forget every lock, album and trash date.
            print(f"[scan] no media files under {MEDIA_ROOT}; keeping the {len(known)} indexed items")
            deletes = []
        if deletes:
            conn.execute("BEGIN IMMEDIATE")
            gone = []
            for p in deletes:
                # Unless a file was stored there after the walk passed (another
                # mtime), or the photo was moved away and back meanwhile.
                f = Path(p)
                if _library_file(f) is not None and f.name in os.listdir(f.parent):   # in this very case
                    continue
                gone += cur.execute(
                    f"SELECT id, path, size, content_hash, edit_version, {', '.join(_KEPT_COLS)} "
                    "FROM media WHERE path = ? AND mtime IS ?", (p, known[p])).fetchall()
            for r in gone:
                _remember_absent(conn, r)
            cur.executemany("INSERT OR REPLACE INTO retired_ids (id, edit_version) VALUES (?, ?)",
                            [(r["id"], r["edit_version"] + 1) for r in gone])
            cur.executemany("DELETE FROM media WHERE id = ?", [(r["id"],) for r in gone])
            cur.execute("DELETE FROM album_media WHERE media_id NOT IN (SELECT id FROM media)")
            # Favorites and people tags stay: the file may come back.
            conn.commit()
            for r in gone:
                invalidate_thumbs(r["id"])

        cur.execute(
            "INSERT OR REPLACE INTO scan_state (key, value) VALUES ('last_scan', ?)",
            (str(time.time()),),
        )
        conn.commit()
        print(
            f"[scan] done: inserted={inserted} updated={updated} "
            f"deleted={len(deletes)} total={_scan_state['total_seen']}"
        )
    finally:
        conn.close()
        with _scan_lock:
            _scan_state["running"] = False


def start_background_scan() -> None:
    t = threading.Thread(target=scan_once, daemon=True, name="scan")
    t.start()


def auto_purge_trash(age_days: int = 60) -> None:
    """Permanently delete media items trashed more than `age_days` ago.
    Removes the file on disk, the index row, the thumbnail, and any cluster
    membership rows. Disabled entirely in read-only/safe mode — the trash
    must never empty itself there."""
    if READ_ONLY:
        return
    cutoff = time.time() - age_days * 86400
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT id FROM media WHERE trashed_at IS NOT NULL AND trashed_at < ?", (cutoff,),
    ).fetchall()
    if rows:
        print(f"[purge] {len(rows)} items past {age_days}-day retention")
    for r in rows:
        _delete_trashed(conn, r["id"], cutoff)
    conn.close()


def _delete_trashed(conn: sqlite3.Connection, mid: str, before: float | None = None) -> bool:
    """Permanently delete one item, if it is (still) in the trash, since
    `before` when given. The write transaction keeps a restore out between the
    check and the deletion; the lock keeps an edit from writing the file back."""
    with _edit_lock:
        if conn.in_transaction:
            conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        try:
            r = conn.execute("SELECT path FROM media WHERE id = ? AND trashed_at IS NOT NULL AND trashed_at < ?",
                             (mid, float("inf") if before is None else before)).fetchone()
            if not r:
                return False
            p = Path(r["path"])
            if not p.exists():
                return False  # disk not mounted? If it is really gone, the next scan drops the row
            if _library_file(p) is not None:   # never delete through a link out of the library
                p.unlink()
            _forget_media(conn, mid)
            conn.commit()
            return True
        except OSError as e:
            print(f"[delete] file delete failed for {mid}: {e}")
            return False              # still in the trash; can be tried again
        finally:
            if conn.in_transaction:
                conn.rollback()


def _forget_media(conn: sqlite3.Connection, mid: str) -> None:
    """Remove every trace of a permanently deleted item: renditions, index
    row, album memberships, favourite, person tags and faces (face groups
    re-counted, emptied ones dropped). A later file at the same path gets
    the same id and must not come back pre-favourited or pre-tagged."""
    invalidate_thumbs(mid)
    _remove_original_backup(mid)
    conn.execute("INSERT OR REPLACE INTO retired_ids (id, edit_version) "
                 "SELECT id, edit_version + 1 FROM media WHERE id = ?", (mid,))
    for table in ("album_media", "favorites", "person_media"):
        conn.execute(f"DELETE FROM {table} WHERE media_id = ?", (mid,))
    conn.execute("DELETE FROM absent_media WHERE id = ?", (mid,))
    try:
        conn.execute("DELETE FROM face_state WHERE media_id = ?", (mid,))
    except sqlite3.OperationalError:
        pass                             # the face indexer has not run
    try:
        groups = [r[0] for r in conn.execute(
            "SELECT DISTINCT cluster_id FROM faces WHERE media_id = ? AND cluster_id IS NOT NULL", (mid,))]
        conn.execute("DELETE FROM faces WHERE media_id = ?", (mid,))
        for cid in groups:
            left = conn.execute("SELECT COUNT(*) FROM faces WHERE cluster_id = ?", (cid,)).fetchone()[0]
            if not left:
                conn.execute("DELETE FROM clusters WHERE id = ?", (cid,))
            else:
                conn.execute(
                    """UPDATE clusters SET count = ?,
                         rep_face_id = CASE WHEN rep_face_id IN (SELECT id FROM faces WHERE cluster_id = ?)
                                            THEN rep_face_id
                                            ELSE (SELECT id FROM faces WHERE cluster_id = ? ORDER BY score DESC LIMIT 1) END
                       WHERE id = ?""", (left, cid, cid, cid))
            for p in (CACHE_DIR / "clusters").glob(f"{cid}-*.jpg"):
                p.unlink(missing_ok=True)
    except sqlite3.OperationalError:
        pass                             # the face indexer has not run
    conn.execute("DELETE FROM media WHERE id = ?", (mid,))


def start_purge_loop(interval_hours: int = 24) -> None:
    def loop():
        while True:
            try:
                auto_purge_trash()
            except Exception as e:
                print(f"[purge] loop error: {e}")
            time.sleep(interval_hours * 3600)

    t = threading.Thread(target=loop, daemon=True, name="purge")
    t.start()


# ---------- Thumbnails ----------


def thumb_path_for(mid: str, size: int = THUMB_SIZE) -> Path:
    # The default size keeps its historical name so existing caches stay valid.
    return THUMB_DIR / (f"{mid}.jpg" if size == THUMB_SIZE else f"{mid}_{size}.jpg")


def preview_path_for(mid: str) -> Path:
    return PREVIEW_DIR / f"{mid}.jpg"


def snap_thumb_size(w) -> int:
    """The smallest allowed size that is at least w (largest if w is bigger)."""
    try:
        w = int(w)
    except (TypeError, ValueError):
        return THUMB_SIZE
    for s in THUMB_SIZES:
        if s >= w:
            return s
    return THUMB_SIZES[-1]


def invalidate_thumbs(mid: str) -> None:
    """Drop every cached rendition of an item (all sizes and the preview);
    called after the file changed or was removed. By name, not by globbing
    the cache: a first scan calls this for every one of 40k files."""
    for p in [thumb_path_for(mid, size) for size in THUMB_SIZES] + [preview_path_for(mid)]:
        try:
            p.unlink()
        except FileNotFoundError:
            pass
        except Exception as e:
            print(f"[thumb] could not remove {p}: {e}")


def make_photo_thumb(src: Path, dst: Path, size: int = THUMB_SIZE, quality: int = 82) -> bool:
    tmp = dst.with_name(f".{dst.name}.{threading.get_ident()}.tmp")
    try:
        with Image.open(src) as im:
            im = ImageOps.exif_transpose(im)
            im.thumbnail((size, size), Image.LANCZOS)
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            im.save(tmp, "JPEG", quality=quality, optimize=True)
        os.replace(tmp, dst)
        return True
    except Exception as e:
        try:
            tmp.unlink()
        except OSError:
            pass
        print(f"[thumb] photo failed {src}: {e}")
        return False


VIDEO_BACKEND = gpu.detect_backend()


def _ffmpeg_thumb_cmd(src: Path, dst: Path, seek: str, backend: str,
                      size: int = THUMB_SIZE) -> list[str]:
    """Build ffmpeg cmd to grab one frame as a JPEG, hardware-decoding when the
    backend supports it (the frame is downloaded to CPU before JPEG encode)."""
    return [
        "ffmpeg", "-loglevel", "error",
        *gpu.thumb_decode_args(backend),
        "-ss", seek, "-i", str(src),
        "-frames:v", "1",
        "-vf", gpu.thumb_scale_vf(backend, size),
        "-y", str(dst),
    ]


def _thumb_brightness(p: Path) -> float:
    try:
        with Image.open(p) as im:
            im = im.convert("L")
            im.thumbnail((64, 64))
            hist = im.histogram()
            total = sum(hist) or 1
            return sum(i * n for i, n in enumerate(hist)) / total
    except Exception:
        return 255.0


def make_video_thumb(src: Path, dst: Path, size: int = THUMB_SIZE) -> bool:
    """Extract a frame, seeking deeper if the early frames are black (common
    at the start of clips). Tries the GPU backend, falls back to CPU."""
    backends = [VIDEO_BACKEND] + ([gpu.CPU] if VIDEO_BACKEND != gpu.CPU else [])
    tmp = dst.with_name(f".{dst.name}.{threading.get_ident()}.tmp.jpg")
    best = dst.with_name(f".{dst.name}.{threading.get_ident()}.best.jpg")
    got = False
    try:
        for seek in ("1", "5", "15", "0"):
            frame_ok = False
            for backend in backends:
                try:
                    cmd = _ffmpeg_thumb_cmd(src, tmp, seek, backend, size)
                    r = subprocess.run(cmd, capture_output=True, timeout=12)
                    if r.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0:
                        frame_ok = True
                        break
                except Exception as e:
                    print(f"[thumb] video {src} ({backend}): {e}")
            if frame_ok:
                os.replace(tmp, best)
                got = True
                if _thumb_brightness(best) > 16:
                    os.replace(best, dst)
                    return True  # bright enough — keep it
        if got and best.exists():
            os.replace(best, dst)
            return True
        return False
    finally:
        for p in (tmp, best):
            try:
                p.unlink()
            except OSError:
                pass


_placeholder_bytes: bytes | None = None


def _placeholder_thumb() -> bytes:
    """A small gray JPEG shown when a thumbnail can't be generated. Built once."""
    global _placeholder_bytes
    if _placeholder_bytes is None:
        im = Image.new("RGB", (THUMB_SIZE, THUMB_SIZE), (40, 40, 44))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=70)
        _placeholder_bytes = buf.getvalue()
    return _placeholder_bytes


def _is_placeholder_file(p: Path) -> bool:
    """True when the cached file is the negative-cache placeholder, not a thumb."""
    ph = _placeholder_thumb()
    try:
        return p.stat().st_size == len(ph) and p.read_bytes() == ph
    except OSError:
        return False


def _ensure_base_thumb(row: sqlite3.Row) -> Path | None:
    """The default-size thumbnail (the one the warmer pre-generates)."""
    p = thumb_path_for(row["id"])
    if p.exists() and p.stat().st_size > 0:
        # A cached placeholder means an earlier attempt failed. Keep the
        # negative cache (no retry per view) but report "no thumb" so the
        # caller serves it short-lived: the web client always asks with ?v=,
        # and a real file on this path would be stamped immutable for a year.
        return None if _is_placeholder_file(p) else p
    src = _library_file(row["path"])
    if src is None:
        return None
    if row["kind"] == "photo":
        ok = make_photo_thumb(src, p)
    else:
        ok = make_video_thumb(src, p)
    if not ok:
        # Negative-cache the failure as the placeholder so unreadable files
        # (e.g. partially recovered videos) cost one attempt, not one per view.
        try:
            p.write_bytes(_placeholder_thumb())
        except Exception:
            pass
    return p if ok else None


def ensure_thumb(row: sqlite3.Row, size: int = THUMB_SIZE) -> Path | None:
    """Thumbnail at one of THUMB_SIZES. Sizes below the default are cut from
    the default thumb (cheap, no source decode); 1024 comes from the source."""
    if size == THUMB_SIZE:
        return _ensure_base_thumb(row)
    p = thumb_path_for(row["id"], size)
    if p.exists() and p.stat().st_size > 0:
        return p
    if size < THUMB_SIZE:
        base = _ensure_base_thumb(row)
        if base is None:
            return None
        # The 32px tier is a colour-and-shape hint, not a picture: quality 40
        # keeps it around 1 KB so a page of them costs less than one thumb.
        ok = make_photo_thumb(base, p, size, quality=40 if size <= 32 else 78)
    else:
        src = _library_file(row["path"])
        if src is None:
            return None
        if row["kind"] == "photo":
            ok = make_photo_thumb(src, p, size)
        else:
            ok = make_video_thumb(src, p, size)
    return p if ok else None


def ensure_preview(row: sqlite3.Row) -> Path | None:
    """Viewer-sized JPEG of a photo (max edge PREVIEW_SIZE, EXIF-rotated,
    HEIC/TIFF flattened). Videos use their largest frame thumbnail."""
    if row["kind"] != "photo":
        return ensure_thumb(row, THUMB_SIZES[-1])
    p = preview_path_for(row["id"])
    if p.exists() and p.stat().st_size > 0:
        return p
    src = _library_file(row["path"])
    if src is None:
        return None
    return p if make_photo_thumb(src, p, PREVIEW_SIZE, quality=86) else None


# ---------- Range responses (video) ----------

_RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")


def _range_stream(path: Path, start: int, end: int, chunk: int = 1024 * 256) -> Iterator[bytes]:
    with path.open("rb") as f:
        f.seek(start)
        remaining = end - start + 1
        while remaining > 0:
            data = f.read(min(chunk, remaining))
            if not data:
                break
            remaining -= len(data)
            yield data


_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def _library_file(path) -> Path | None:
    """The file behind an index row, or None when it is gone or leads out of
    the library: a symbolic link to ~/.ssh/id_rsa named key.jpg must never
    be read, rendered, rewritten or served (REQ-SEC-001)."""
    p = Path(path)
    try:
        if not p.resolve().is_relative_to(MEDIA_ROOT.resolve()):
            return None
        return p if p.exists() else None
    except (OSError, RuntimeError):     # RuntimeError: a symlink loop
        return None


def _download_name(path: Path) -> str:
    """The name sent in Content-Disposition. Line breaks and other control
    characters are legal in file names but not in a header."""
    return _CONTROL_CHARS.sub("_", path.name)


def _send_as_jpeg(src: Path):
    """A photo as an EXIF-rotated JPEG, for clients that cannot show its
    format; 422 when the file cannot be decoded."""
    try:
        with Image.open(src) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=90)
    except Exception:
        abort(422, "This photo could not be decoded; the file may be damaged.")
    buf.seek(0)
    return send_file(buf, mimetype="image/jpeg")


def serve_with_range(path: Path, mime: str | None) -> Response:
    """The file, honouring a single HTTP byte range as RFC 7233 describes:
    `a-b`, `a-` and the suffix form `-n` (the last n bytes, which players use
    to read an MP4 index stored at the end)."""
    size = path.stat().st_size
    m = _RANGE_RE.fullmatch((request.headers.get("Range") or "").strip())
    a, b = (m.group(1), m.group(2)) if m else ("", "")
    if not m or not (a or b) or (a and b and int(b) < int(a)):
        # No Range, another unit, several ranges or a malformed one: the RFC
        # says ignore it and send the whole file (werkzeug would answer 416).
        request.environ.pop("HTTP_RANGE", None)
        return send_file(path, mimetype=mime, conditional=True, download_name=_download_name(path))
    if a:
        start = int(a)
        end = min(int(b), size - 1) if b else size - 1
    else:
        n = int(b)
        start, end = (max(0, size - n), size - 1) if n else (size, size - 1)
    if start >= size or start > end:
        resp = Response(status=416)
        resp.headers["Content-Range"] = f"bytes */{size}"
        return resp
    length = end - start + 1
    resp = Response(
        _range_stream(path, start, end),
        status=206,
        mimetype=mime or "application/octet-stream",
        direct_passthrough=True,
    )
    resp.headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    resp.headers["Accept-Ranges"] = "bytes"
    resp.headers["Content-Length"] = str(length)
    return resp


# ---------- App ----------

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024 * 1024  # 8 GiB upload cap


# Registered first so every answer is timed, including the 401/404 the
# auth hook gives before any other hook runs.
@app.before_request
def _start_timer():
    g.t0 = time.perf_counter()


# ---------- Request parsing ----------
# Malformed input is the client's mistake: answer 400, never a 500.

def _int_arg(name: str, default: int | None, lo: int | None = None, hi: int | None = None) -> int | None:
    """An integer query parameter: missing -> default, not an integer -> 400,
    out of [lo, hi] -> clamped."""
    raw = request.args.get(name)
    if raw is None:
        return default
    try:
        v = int(raw)
    except ValueError:
        abort(400, f"{name} must be an integer")
    if lo is not None:
        v = max(lo, v)
    if hi is not None:
        v = min(hi, v)
    return v


def _float_arg(name: str, default: float | None = None) -> float:
    """A finite number from the query string; missing without a default,
    not a number, NaN or infinite -> 400."""
    raw = request.args.get(name)
    if raw is None:
        if default is None:
            abort(400, f"{name} required")
        return default
    try:
        v = float(raw)
    except ValueError:
        abort(400, f"{name} must be a number")
    if v != v or v in (float("inf"), float("-inf")):
        abort(400, f"{name} must be a finite number")
    return v


def _json_obj() -> dict:
    """The request's JSON object; no body -> {}, anything but an object -> 400."""
    try:
        body = request.get_json(silent=True)
    except RecursionError:          # silent=True only covers ValueError
        abort(400, "JSON nested too deeply")
    if body is None:
        return {}
    if not isinstance(body, dict):
        abort(400, "expected a JSON object")
    return body


def _str_field(body: dict, key: str, default: str = "") -> str:
    """A string field of a JSON body; null -> default, other types -> 400."""
    v = body.get(key)
    if v is None:
        return default
    if not isinstance(v, str):
        abort(400, f"{key} must be a string")
    return v


# ---------- Accounts, sessions, Locked folder ----------

SESSION_COOKIE = "chitra_session"
# The Locked folder stays open only while it is being used: every request
# that touches locked content extends the window by this much; after that
# long without one it is locked again and the password is needed.
UNLOCK_IDLE_SECONDS = int(os.environ.get("UNLOCK_IDLE_SECONDS", "60"))
# Paths that work without a login even once accounts exist.
_OPEN_PREFIXES = ("/s/", "/static/")
# Logging out needs no valid session (an expired one must still be able to
# sign out), and the favicon is an empty 204 a browser asks for on its own.
_OPEN_PATHS = {"/", "/api/health", "/api/login", "/api/auth/state", "/api/logout", "/favicon.ico"}


def _hash_password(pw: str) -> str:
    import secrets
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1)
    return f"scrypt${salt.hex()}${h.hex()}"


def _check_password(pw: str, stored: str) -> bool:
    try:
        _, salt, h = stored.split("$")
        got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1)
        import hmac
        return hmac.compare_digest(got.hex(), h)
    except Exception:
        return False


def auth_required() -> bool:
    return db().execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None


def current_user():
    return getattr(g, "user", None)


def session_unlocked() -> bool:
    s = getattr(g, "session", None)
    return bool(s and s["unlocked_until"] > time.time())


def _session_token() -> str | None:
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip() or None
    # Never from the query string: URLs end up in logs, history and Referer.
    return request.cookies.get(SESSION_COOKIE) or None


@app.before_request
def _auth():
    g.user = None
    g.session = None
    tok = _session_token()
    if tok:
        s = db().execute("SELECT * FROM sessions WHERE token = ?", (tok,)).fetchone()
        if s:
            u = db().execute("SELECT id, name, role FROM users WHERE id = ?", (s["user_id"],)).fetchone()
            if u:
                g.user, g.session = u, s
                if time.time() - s["last_seen"] > 300:
                    db().execute("UPDATE sessions SET last_seen = ? WHERE token = ?", (time.time(), tok))
                    db().commit()
    p = request.path
    # Sliding window: activity on locked content keeps the Locked folder open.
    if g.session and g.session["unlocked_until"] > time.time() and _touches_locked(p):
        db().execute("UPDATE sessions SET unlocked_until = ? WHERE token = ?",
                     (time.time() + UNLOCK_IDLE_SECONDS, g.session["token"]))
        db().commit()
    if p in _OPEN_PATHS or p.startswith(_OPEN_PREFIXES) or request.method == "OPTIONS":
        return None
    # Bootstrap: creating the very first user needs no login.
    if p == "/api/users" and request.method == "POST" and not auth_required():
        return None
    if g.user is None and auth_required():
        return jsonify({"ok": False, "error": "login required"}), 401
    # Members may add and organise (upload, favourites, albums, people, shares)
    # but never delete or rewrite anything: only admins do that.
    if g.user is not None and g.user["role"] != "admin" and _member_blocked(p, request.method):
        return jsonify({"ok": False, "error": "members cannot delete or change files: ask an admin"}), 403
    # Every per-item route (thumb, preview, play, full, stream, info, edit,
    # rotate, favorite, trash, share...) 404s for a locked item unless it is
    # mine and my session is unlocked.
    m = re.match(r"^/api/media/([0-9a-f]{16})(?:/|$)", p)
    if m:
        _visible_or_404(m.group(1))
    return None


def _member_blocked(p: str, method: str) -> bool:
    """Destructive for members: every DELETE (albums, shares, album items,
    person tags), trash/purge, and anything that rewrites or moves files."""
    if method == "DELETE":
        return True
    if method in ("GET", "HEAD", "OPTIONS"):
        return False
    if p in ("/api/media/batch_trash", "/api/media/batch_delete", "/api/media/batch_restore",
             "/api/media/move", "/api/uploads/organize", "/api/rescan"):
        return True
    return p.endswith(("/trash", "/restore", "/edit", "/rotate", "/revert"))


def _touches_locked(p: str) -> bool:
    """Is this request about my locked content (the Locked folder listing, a
    locked item, a locked album)? Only those count as activity there."""
    uid = g.user["id"]
    if p == "/api/media" and request.args.get("locked") in ("1", "true"):
        return True
    m = re.match(r"^/api/media/([0-9a-f]{16})(?:/|$)", p)
    if m:
        r = db().execute("SELECT private_to FROM media WHERE id = ?", (m.group(1),)).fetchone()
        return bool(r and r["private_to"] == uid)
    m = re.match(r"^/api/user_albums/(\d+)(?:/|$)", p)
    if m:
        r = db().execute("SELECT private_to FROM albums WHERE id = ?", (int(m.group(1)),)).fetchone()
        return bool(r and r["private_to"] == uid)
    return False


def _require_admin():
    u = current_user()
    if not u or u["role"] != "admin":
        abort(403, "admin only")


def visible_clause(alias: str = "m") -> str:
    """SQL condition every listing appends: locked items never show up in
    feeds, search, albums, people, places or memories. The Locked folder
    view (list_media?locked=1) is the one place that lists them."""
    return f"{alias}.private_to IS NULL"


def _can_see(row) -> bool:
    """Single-item rule: public, or mine while my session is unlocked."""
    pt = row["private_to"] if "private_to" in row.keys() else None
    if pt is None:
        return True
    u = current_user()
    return bool(u and u["id"] == pt and session_unlocked())


def _visible_or_404(mid: str):
    r = db().execute("SELECT private_to FROM media WHERE id = ?", (mid,)).fetchone()
    if not r or not _can_see(r):
        abort(404)
    g.locked_item = r["private_to"] is not None


@app.get("/api/auth/state")
def auth_state():
    u = current_user()
    return jsonify({
        "auth_required": auth_required(),
        "user": dict(u) if u else None,
        "unlocked": session_unlocked(),
        "unlock_idle_seconds": UNLOCK_IDLE_SECONDS,
        # Members add and organise but never delete or rewrite files; the
        # Trash is admin-only.
        "can_delete": u is None or u["role"] == "admin",
    })


@app.post("/api/login")
def login():
    import secrets
    body = _json_obj()
    name = str(body.get("name") or "").strip()
    pw = str(body.get("password") or "")
    u = db().execute("SELECT * FROM users WHERE name = ?", (name,)).fetchone()
    if not u or not _check_password(pw, u["password_hash"]):
        return jsonify({"ok": False, "error": "wrong name or password"}), 401
    tok = secrets.token_urlsafe(32)
    now = time.time()
    db().execute("INSERT INTO sessions (token, user_id, created_at, last_seen, device) VALUES (?,?,?,?,?)",
                 (tok, u["id"], now, now, str(body.get("device") or request.headers.get("User-Agent", ""))[:120]))
    db().commit()
    resp = jsonify({"ok": True, "token": tok, "user": {"id": u["id"], "name": u["name"], "role": u["role"]}})
    # Browsers: the cookie lets <img>/<video> requests authenticate too.
    # HttpOnly: page scripts never need it, so an injected one cannot read it.
    resp.set_cookie(
        SESSION_COOKIE,
        tok,
        max_age=365 * 24 * 3600,
        httponly=True,
        secure=request.is_secure,
        samesite="Lax",
        path="/",
    )
    return resp


@app.post("/api/logout")
def logout():
    tok = _session_token()
    if tok:
        db().execute("DELETE FROM sessions WHERE token = ?", (tok,))
        db().commit()
    resp = jsonify({"ok": True})
    resp.delete_cookie(SESSION_COOKIE, path="/")
    return resp


@app.get("/api/users")
def list_users():
    _require_admin()
    rows = db().execute("SELECT id, name, role, created_at FROM users ORDER BY id").fetchall()
    return jsonify([dict(r) for r in rows])


@app.post("/api/users")
def create_user():
    """Admin creates users. With no users yet, whoever calls this creates
    the first account, which is the admin."""
    body = _json_obj()
    name = str(body.get("name") or "").strip()
    pw = str(body.get("password") or "")
    # Fail closed: admin only when explicitly asked for. Anything else -- a missing
    # field, a typo, a client that drops the value -- is a member.
    role = "admin" if body.get("role") == "admin" else "member"
    bootstrap = not auth_required()
    if not bootstrap:
        _require_admin()
    else:
        role = "admin"
    if not name or len(pw) < 4:
        abort(400, "name and a password of at least 4 characters required")
    try:
        cur = db().execute("INSERT INTO users (name, password_hash, role, created_at) VALUES (?,?,?,?)",
                           (name, _hash_password(pw), role, time.time()))
    except sqlite3.IntegrityError:
        abort(409, "name taken")
    db().commit()
    return jsonify({"ok": True, "user": {"id": cur.lastrowid, "name": name, "role": role}})


@app.delete("/api/users/<int:uid>")
def delete_user(uid: int):
    _require_admin()
    if uid == current_user()["id"]:
        abort(400, "cannot delete yourself")
    # Their locked items become visible again rather than orphaned forever.
    db().execute("UPDATE media SET private_to = NULL WHERE private_to = ?", (uid,))
    db().execute("UPDATE albums SET private_to = NULL WHERE private_to = ?", (uid,))
    db().execute("UPDATE absent_media SET state = json_set(state, '$.private_to', NULL) "
                 "WHERE json_extract(state, '$.private_to') = ?", (uid,))
    db().execute("DELETE FROM sessions WHERE user_id = ?", (uid,))
    n = db().execute("DELETE FROM users WHERE id = ?", (uid,)).rowcount
    db().commit()
    google_photos.forget_user(uid)      # after the commit: it talks to Google
    if not n:
        abort(404)
    return jsonify({"ok": True})


@app.post("/api/users/me/password")
def change_password():
    u = current_user()
    if not u:
        abort(401)
    body = _json_obj()
    row = db().execute("SELECT password_hash FROM users WHERE id = ?", (u["id"],)).fetchone()
    if not _check_password(str(body.get("old") or ""), row["password_hash"]):
        return jsonify({"ok": False, "error": "wrong password"}), 403
    new = str(body.get("new") or "")
    if len(new) < 4:
        abort(400, "password of at least 4 characters required")
    db().execute("UPDATE users SET password_hash = ? WHERE id = ?", (_hash_password(new), u["id"]))
    # A new password signs out every other device: a changed password is
    # usually a leaked one.
    db().execute("DELETE FROM sessions WHERE user_id = ? AND token != ?", (u["id"], g.session["token"]))
    db().commit()
    return jsonify({"ok": True})


@app.post("/api/locked/unlock")
def locked_unlock():
    """Open the Locked folder for this session: the account password again,
    like Google Photos asks for device auth. Admins only: members have no
    Locked folder and never see locked content."""
    u = current_user()
    if not u:
        abort(401)
    _require_admin()
    body = _json_obj()
    row = db().execute("SELECT password_hash FROM users WHERE id = ?", (u["id"],)).fetchone()
    if not _check_password(str(body.get("password") or ""), row["password_hash"]):
        return jsonify({"ok": False, "error": "wrong password"}), 403
    until = time.time() + UNLOCK_IDLE_SECONDS
    db().execute("UPDATE sessions SET unlocked_until = ? WHERE token = ?", (until, g.session["token"]))
    db().commit()
    return jsonify({"ok": True, "unlocked_until": until})


@app.post("/api/locked/lock")
def locked_lock():
    if g.session:
        db().execute("UPDATE sessions SET unlocked_until = 0 WHERE token = ?", (g.session["token"],))
        db().commit()
    return jsonify({"ok": True})


@app.post("/api/media/lock")
def lock_media():
    """Move items into my Locked folder. They vanish from every view and
    every other account; public share links on them are revoked."""
    u = current_user()
    if not u:
        abort(401)
    _require_admin()
    ids = _batch_ids()
    cur = db().executemany(
        "UPDATE media SET private_to = ?, share_token = NULL WHERE id = ? AND private_to IS NULL",
        [(u["id"], i) for i in ids])
    db().commit()
    return jsonify({"ok": True, "locked": cur.rowcount})


@app.post("/api/media/unlock")
def unlock_media():
    u = current_user()
    if not u or not session_unlocked():
        abort(401)
    _require_admin()
    ids = _batch_ids()
    cur = db().executemany(
        "UPDATE media SET private_to = NULL WHERE id = ? AND private_to = ?",
        [(i, u["id"]) for i in ids])
    db().commit()
    return jsonify({"ok": True, "unlocked": cur.rowcount})


@app.post("/api/albums/lock")
def lock_folder_album():
    """Lock every item of a folder album (a library folder, or a phone folder
    with {"album": "uploads", "folder": ...}) into my Locked folder. Folder
    albums are derived from paths, so this locks their members."""
    u = current_user()
    if not u:
        abort(401)
    _require_admin()
    body = _json_obj()
    album, folder = str(body.get("album") or ""), body.get("folder")
    if not album:
        abort(400, "album required")
    if album == "uploads":
        where, args = "uploaded = 1", []
    else:
        where, args = "album = ?", [album]
    if folder:
        where += " AND source_folder = ?"
        args.append(str(folder))
    cur = db().execute(
        f"UPDATE media SET private_to = ?, share_token = NULL WHERE {where} AND private_to IS NULL",
        [u["id"], *args])
    top = MEDIA_ROOT if album == "_root" else MEDIA_ROOT / album
    _lock_absent(db(), u["id"], lambda a, state: (
        (state.get("uploaded") if album == "uploads"
         else Path(a["path"]).parent == top if album == "_root"
         else Path(a["path"]).is_relative_to(top))
        and (not folder or state.get("source_folder") == str(folder))))
    db().commit()
    return jsonify({"ok": True, "locked": cur.rowcount})


@app.post("/api/user_albums/<int:aid>/lock")
def lock_album(aid: int):
    u = current_user()
    if not u:
        abort(401)
    _require_admin()
    if not db().execute("SELECT 1 FROM albums WHERE id = ? AND private_to IS NULL", (aid,)).fetchone():
        abort(404)
    db().execute("UPDATE albums SET private_to = ?, share_token = NULL WHERE id = ?", (u["id"], aid))
    db().execute("""UPDATE media SET private_to = ?, share_token = NULL
                    WHERE private_to IS NULL AND id IN (SELECT media_id FROM album_media WHERE album_id = ?)""",
                 (u["id"], aid))
    _lock_absent(db(), u["id"], lambda a, state: any(m[0] == aid for m in json.loads(a["albums"])))
    db().commit()
    return jsonify({"ok": True})


@app.post("/api/user_albums/<int:aid>/unlock")
def unlock_album(aid: int):
    u = current_user()
    if not u or not session_unlocked():
        abort(401)
    _require_admin()
    if not db().execute("SELECT 1 FROM albums WHERE id = ? AND private_to = ?", (aid, u["id"])).fetchone():
        abort(404)
    db().execute("UPDATE albums SET private_to = NULL WHERE id = ?", (aid,))
    db().execute("""UPDATE media SET private_to = NULL
                    WHERE private_to = ? AND id IN (SELECT media_id FROM album_media WHERE album_id = ?)""",
                 (u["id"], aid))
    db().commit()
    return jsonify({"ok": True})


@app.before_request
def _readonly_guard():
    """Safe mode: reversible and additive actions pass; nothing that would
    modify or destroy an existing media file is allowed. Trash is fine —
    it's a flag — but the trash can never be emptied."""
    if not READ_ONLY or request.method in ("GET", "HEAD", "OPTIONS"):
        return None
    allowed = (
        request.path in ("/api/rescan", "/api/upload", "/api/upload/check",
                         "/api/uploads/organize", "/api/media/move",
                         "/api/media/batch_trash", "/api/media/batch_restore")
        # A share token is a column, not a file: making or revoking one
        # leaves every byte of media untouched.
        or request.path.endswith(("/favorite", "/trash", "/restore", "/name", "/merge", "/share"))
        # Face/person labels and manual albums describe the library rather
        # than the files in it: neither writes a byte to any media.
        or request.path.startswith(("/api/persons", "/api/user_albums", "/api/users", "/api/login",
                                    "/api/logout", "/api/locked", "/api/media/lock", "/api/media/unlock",
                                    "/api/albums/lock",
                                    # Sends copies out, or adds files like an upload does.
                                    "/api/google"))
    )
    if not allowed:
        return jsonify({"ok": False, "error": "read-only library"}), 403


LOG_REQUESTS = os.environ.get("LOG_REQUESTS", "1").lower() in ("1", "true", "yes")


_SECRET_PARAMS = {"session", "token", "password", "code", "state"}


def _loggable_path() -> str:
    """The request path and query with credential-looking values redacted:
    a client that puts a token in a URL must not put it in the log too."""
    path = re.sub(r"^/s/(a/)?[^/]+", r"/s/\1***", request.path)   # a share link is its own password
    if not request.args:
        return path
    from urllib.parse import urlencode
    pairs = [(k, "***" if k.lower() in _SECRET_PARAMS else v) for k, v in request.args.items(multi=True)]
    return f"{path}?{urlencode(pairs)}"


@app.after_request
def _timing(resp):
    """Server-Timing lets a browser's devtools (and tests/bench_latency.py)
    see how long the app itself took, separate from network time."""
    if g.get("locked_item"):
        # Never left in a browser or proxy cache once the folder is locked again.
        resp.headers["Cache-Control"] = "private, no-store"
    t0 = g.pop("t0", None)
    if t0 is not None:
        ms = (time.perf_counter() - t0) * 1000
        resp.headers["Server-Timing"] = f"app;dur={ms:.1f}"
        if LOG_REQUESTS:
            print(f"[req] {request.method} {_loggable_path()} "
                  f"{resp.status_code} {ms:.1f}ms", flush=True)
    return resp


@app.teardown_appcontext
def _close_db(_exc):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


@app.get("/api/health")
def health():
    cur = db().execute("SELECT COUNT(*) AS n FROM media")
    n = cur.fetchone()["n"]
    # Cheap capability check: semantic search only works once CLIP embeddings exist.
    # The clip_embedding column itself only appears after the CLIP indexer runs.
    try:
        clip_n = db().execute(
            "SELECT COUNT(*) AS n FROM media "
            "WHERE clip_embedding IS NOT NULL AND length(clip_embedding) > 0"
        ).fetchone()["n"]
    except sqlite3.OperationalError:
        clip_n = 0
    try:
        ui_version = int((APP_DIR / "static" / "index.html").stat().st_mtime)
    except OSError:
        ui_version = 0
    return jsonify(
        {
            "ok": True,
            # Web client compares this on each health refresh and reloads
            # itself when the page on disk is newer than the one it runs.
            "ui_version": ui_version,
            "media_root": str(MEDIA_ROOT),
            "media_root_exists": MEDIA_ROOT.exists(),
            "heic_supported": HEIC_OK,
            "items_indexed": n,
            "clip_indexed": clip_n,
            "scan": dict(_scan_state),
        }
    )


@app.post("/api/rescan")
def rescan():
    start_background_scan()
    return jsonify({"ok": True, "scan": dict(_scan_state)})


@app.get("/api/media")
def list_media():
    # The page cap keeps OFFSET inside SQLite's 64-bit integers.
    page = _int_arg("page", 1, lo=1, hi=10 ** 9)
    per_page = _int_arg("per_page", 60, lo=1, hi=200)
    kind = request.args.get("kind")
    album = request.args.get("album")
    camera = request.args.get("camera")
    q = request.args.get("q")
    favorites_only = request.args.get("favorites") in ("1", "true")
    year = request.args.get("year")
    month = request.args.get("month")

    trashed_only = request.args.get("trashed") in ("1", "true")
    archived_only = request.args.get("archived") in ("1", "true")
    if trashed_only and g.user is not None and g.user["role"] != "admin":
        abort(403, "the Trash is admin-only")

    sort = request.args.get("sort", "taken")

    sql_select = (
        "SELECT m.id,m.name,m.kind,m.ext,m.mime,m.size,m.taken_at,"
        "m.width,m.height,m.album,m.trashed_at,m.archived,m.edit_version,m.added_at, "
        "CASE WHEN f.media_id IS NULL THEN 0 ELSE 1 END AS favorite "
        "FROM media m LEFT JOIN favorites f ON f.media_id = m.id"
    )
    where: list[str] = []
    args: list = []
    # ?locked=1 lists my Locked folder (session must be unlocked); every
    # other listing leaves locked items out.
    locked_view = request.args.get("locked") in ("1", "true")
    if locked_view:
        u = current_user()
        if not u or not session_unlocked():
            abort(401, "unlock the Locked folder first")
        _require_admin()
        where.append("m.private_to = ?")
        args.append(u["id"])
    else:
        u = current_user()
        if trashed_only and u and u["role"] == "admin" and session_unlocked():
            # My Trash also shows my own locked items, but only while the
            # Locked folder is open; nobody else - other admins included -
            # ever sees them there.
            where.append(f"({visible_clause()} OR m.private_to = ?)")
            args.append(u["id"])
        else:
            where.append(visible_clause())
    if trashed_only:
        where.append("m.trashed_at IS NOT NULL")
    elif archived_only:
        where.append("m.archived = 1 AND m.trashed_at IS NULL")
    else:
        where.append("m.trashed_at IS NULL AND m.archived = 0")
    if kind in ("photo", "video"):
        where.append("m.kind = ?")
        args.append(kind)
    if request.args.get("dated") in ("1", "true"):
        where.append("m.taken_at IS NOT NULL")
    if request.args.get("undated") in ("1", "true"):
        where.append("m.taken_at IS NULL")
    folder = request.args.get("folder")
    if album == "uploads":
        # The uploads feed: everything that came through /api/upload, whether
        # it was filed into a camera folder or still sits in uploads/.
        where.append("m.uploaded = 1")
    elif album:
        where.append("m.album = ?")
        args.append(album)
    elif not (trashed_only or camera or favorites_only or year or folder or locked_view):
        # Phone-backup uploads stay out of the plain browse feeds; explicit
        # camera/favorites/album/year filters see them (search does not), and
        # the Locked folder shows everything its owner locked.
        where.append("m.album != 'uploads'")
    if camera:
        # Match by model when set, else by make (the friendly label can be either).
        where.append("COALESCE(m.camera_model, m.camera_make) = ?")
        args.append(camera)
    if favorites_only:
        where.append("f.media_id IS NOT NULL")
    if q and "\x00" in q:
        where.append("0")               # no file name contains NUL: nothing matches
    elif q:
        # Literal match: % and _ typed by a user are characters, not
        # wildcards; fold() is Unicode case folding (SQLite's LOWER() only
        # knows ASCII, so "ÉTÉ" never found "été.jpg").
        pattern = q.casefold().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where.append("fold(m.name) LIKE ? ESCAPE '\\'")
        args.append(f"%{pattern}%")
        # Search is scoped to the curated library: skip phone-backup uploads
        # and unknown-date items. An explicit album (the Uploads view itself)
        # is the exception, otherwise searching there could never match.
        if not album:
            where.append("m.album != 'uploads'")
        where.append("m.taken_at IS NOT NULL")
    if folder:
        # A phone folder (source_folder), on its own or within the uploads feed.
        where.append("m.source_folder = ?")
        args.append(folder)
    if year:
        try:
            y = int(year)
            start = time.mktime(time.struct_time((y, 1, 1, 0, 0, 0, 0, 1, -1)))
            end = time.mktime(time.struct_time((y + 1, 1, 1, 0, 0, 0, 0, 1, -1)))
            where.append("COALESCE(m.taken_at, m.mtime) >= ?")
            where.append("COALESCE(m.taken_at, m.mtime) < ?")
            args.extend([start, end])
        except (ValueError, OverflowError):
            pass
    if month and year:
        try:
            y, mo = int(year), int(month)
            start = time.mktime(time.struct_time((y, mo, 1, 0, 0, 0, 0, 1, -1)))
            ny, nm = (y + 1, 1) if mo == 12 else (y, mo + 1)
            end = time.mktime(time.struct_time((ny, nm, 1, 0, 0, 0, 0, 1, -1)))
            where.append("COALESCE(m.taken_at, m.mtime) >= ?")
            where.append("COALESCE(m.taken_at, m.mtime) < ?")
            args.extend([start, end])
        except (ValueError, OverflowError):
            pass

    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    # Pick the ORDER BY that matches an index prefix (see init_db). A dated
    # feed is ordered by taken_at alone (identical to the COALESCE when
    # taken_at is never NULL), an undated feed by mtime alone.
    if sort == "added":
        # added_at is backfilled from mtime at every startup (init_db), so the
        # column alone is enough and idx_media_added serves the sort; a
        # COALESCE here would force a temp B-tree over the whole album.
        order = "m.added_at DESC"
    elif request.args.get("dated") in ("1", "true"):
        order = "m.taken_at DESC"
    elif request.args.get("undated") in ("1", "true"):
        order = "m.mtime DESC"
    else:
        order = "COALESCE(m.taken_at, m.mtime) DESC"
    sql = sql_select + where_sql + f" ORDER BY {order} LIMIT ? OFFSET ?"
    args_full = args + [per_page, (page - 1) * per_page]
    rows = [dict(r) for r in db().execute(sql, args_full).fetchall()]
    # The favorites join only matters when filtering on it; skipping it lets
    # the count run as a covering-index walk.
    count_from = (
        "FROM media m LEFT JOIN favorites f ON f.media_id = m.id"
        if favorites_only else "FROM media m"
    )
    total = db().execute(
        "SELECT COUNT(*) AS n " + count_from + where_sql, args,
    ).fetchone()["n"]
    return jsonify(
        {"page": page, "per_page": per_page, "total": total, "items": rows}
    )


MEMORY_LABELS = [
    "beach trip", "family gathering", "birthday party", "wedding",
    "hiking outdoors", "food and dining", "city travel", "sunset",
    "concert or event", "kids playing", "pets", "celebration",
    "graduation", "holiday lights", "snow day", "everyday moments",
]


def _memory_title_for(item_ids: list[str]) -> str | None:
    """Zero-shot label a group of memory items using their CLIP embeddings."""
    if not item_ids:
        return None
    if _clip_state["embs"] is None:
        if not _load_clip_index():
            return None
    try:
        import numpy as np
        import torch
    except Exception:
        return None
    id_to_idx = {mid: i for i, mid in enumerate(_clip_state["ids"])}
    idxs = [id_to_idx[i] for i in item_ids if i in id_to_idx]
    if not idxs:
        return None
    img_mean = _clip_state["embs"][idxs].mean(axis=0)
    img_mean = img_mean / (np.linalg.norm(img_mean) + 1e-8)
    with torch.no_grad():
        tok = _clip_state["tok"]([f"a photo of {x}" for x in MEMORY_LABELS]).to(_clip_state["device"])
        tf = _clip_state["model"].encode_text(tok)
        tf = tf / tf.norm(dim=-1, keepdim=True)
        tf_np = tf.cpu().to(torch.float32).numpy()
    sims = tf_np @ img_mean
    best = int(sims.argmax())
    return MEMORY_LABELS[best].title()


@app.get("/api/memories")
def memories():
    """Media from the same month+day as today, across all past years.
    Google-Photos-style 'On this day' / 'Memories'. Group titles are auto-
    generated via CLIP zero-shot classification when embeddings are available."""
    _int_arg("days", 0, lo=0)           # accepted for compatibility, not used
    now = time.localtime()
    target_md = (now.tm_mon, now.tm_mday)
    # "Today" is the server's local day, so each photo's day is too: in UTC
    # an early-morning photo in India falls on the previous day. Archived
    # photos are kept out of Memories, as in Google Photos.
    rows = db().execute(
        f"""SELECT {_VIEWER_COLS},
                  strftime('%Y', COALESCE(m.taken_at, m.mtime), 'unixepoch', 'localtime') AS year,
                  strftime('%m-%d', COALESCE(m.taken_at, m.mtime), 'unixepoch', 'localtime') AS md
           FROM media m LEFT JOIN favorites fav ON fav.media_id = m.id
           WHERE strftime('%m-%d', COALESCE(m.taken_at, m.mtime), 'unixepoch', 'localtime') = ?
             AND m.trashed_at IS NULL AND m.private_to IS NULL AND m.archived = 0
           ORDER BY m.taken_at DESC""",
        (f"{target_md[0]:02d}-{target_md[1]:02d}",),
    ).fetchall()
    result = [dict(r) for r in rows]
    by_year: dict[str, list] = {}
    for r in result:
        by_year.setdefault(r["year"], []).append(r)
    grouped = []
    for y, its in sorted(by_year.items(), reverse=True):
        title = _memory_title_for([i["id"] for i in its]) or "Memories"
        grouped.append({"year": y, "title": title, "items": its})
    return jsonify({"month_day": f"{target_md[0]:02d}-{target_md[1]:02d}", "groups": grouped})


_clip_state: dict = {"model": None, "tok": None, "embs": None, "ids": None}
_clip_lock = threading.Lock()


def _load_clip_index():
    """Lazy-load CLIP model + image embedding matrix on first semantic search.
    Single-flight: concurrent first callers (the app fires /memories and
    /search together) wait for one load instead of each loading a model."""
    if _clip_state["embs"] is not None:
        return True
    with _clip_lock:
        if _clip_state["embs"] is not None:
            return True
        return _load_clip_index_locked()


def _load_clip_index_locked():
    try:
        import numpy as np
        import open_clip
        import torch
    except Exception:
        return False
    try:
        cur = db().execute(
            "SELECT id, clip_embedding FROM media "
            "WHERE clip_embedding IS NOT NULL AND length(clip_embedding) > 0 "
            "AND trashed_at IS NULL "
            # search scope: curated library only (no uploads, no unknown-date)
            "AND album != 'uploads' AND taken_at IS NOT NULL"
        )
    except sqlite3.OperationalError:
        # clip_embedding column only exists once clip_indexer.py has run.
        return False
    ids, embs = [], []
    for r in cur.fetchall():
        ids.append(r["id"])
        embs.append(np.frombuffer(r["clip_embedding"], dtype=np.float32))
    if not embs:
        return False
    device = gpu.torch_device(torch)
    model, _, _ = open_clip.create_model_and_transforms("ViT-B-32", pretrained="openai")
    model = model.to(device).eval()
    _clip_state["ids"] = ids
    _clip_state["model"] = model
    _clip_state["tok"] = open_clip.get_tokenizer("ViT-B-32")
    _clip_state["device"] = device
    # Publish embs last so the unlocked fast-path check never sees partial init.
    _clip_state["embs"] = np.stack(embs)
    return True


@app.get("/api/search_semantic")
def search_semantic():
    """Free-text image search backed by CLIP. q=<query>&top_k=80"""
    q = request.args.get("q", "").strip()
    if not q:
        abort(400, "q required")
    top_k = _int_arg("top_k", 80, lo=1, hi=200)
    if not _load_clip_index():
        abort(503, "clip index not built yet; run clip_indexer.py")
    import numpy as np
    import torch

    with torch.no_grad():
        text = _clip_state["tok"]([q]).to(_clip_state["device"])
        tf = _clip_state["model"].encode_text(text)
        tf = tf / tf.norm(dim=-1, keepdim=True)
        tf_np = tf.cpu().to(torch.float32).numpy()[0]
    sims = _clip_state["embs"] @ tf_np  # (N,)
    # argpartition needs k < N: a small library (or a phone asking for 200)
    # has fewer embeddings than that, and then every one of them is a result.
    k = min(top_k, len(sims))
    top_idx = np.argpartition(-sims, k)[:k] if k < len(sims) else np.arange(len(sims))
    top_idx = top_idx[np.argsort(-sims[top_idx])]
    top_ids = [_clip_state["ids"][i] for i in top_idx]
    # Hydrate full media rows in order
    placeholders = ",".join(["?"] * len(top_ids))
    rows = db().execute(
        f"SELECT id,name,kind,ext,mime,size,taken_at,width,height,album, m.edit_version, "
        f"CASE WHEN f.media_id IS NULL THEN 0 ELSE 1 END AS favorite, "
        f"m.trashed_at, m.archived "
        f"FROM media m LEFT JOIN favorites f ON f.media_id = m.id "
        f"WHERE m.id IN ({placeholders}) "
        # The matrix was loaded once; trash and locks since then apply here.
        f"AND m.album != 'uploads' AND m.taken_at IS NOT NULL AND m.private_to IS NULL "
        f"AND m.trashed_at IS NULL",
        top_ids,
    ).fetchall()
    by_id = {r["id"]: dict(r) for r in rows}
    ordered = [by_id[i] for i in top_ids if i in by_id]
    return jsonify({"q": q, "total": len(ordered), "items": ordered})


@app.get("/api/timeline")
def timeline():
    """Return counts grouped by year, then month — for Google-Photos-style scrubber."""
    # Counts what the feeds show (no trashed, archived or locked items), by
    # the same local-time months the ?year=&month= filter uses.
    rows = db().execute(
        """SELECT strftime('%Y', COALESCE(taken_at, mtime), 'unixepoch', 'localtime') AS y,
                  strftime('%m', COALESCE(taken_at, mtime), 'unixepoch', 'localtime') AS m,
                  COUNT(*) AS n
           FROM media
           WHERE private_to IS NULL AND trashed_at IS NULL AND archived = 0
           GROUP BY y, m
           ORDER BY y DESC, m DESC"""
    ).fetchall()
    return jsonify([dict(r) for r in rows])


@app.post("/api/media/<mid>/trash")
def trash_media(mid: str):
    db().execute("UPDATE media SET trashed_at = ? WHERE id = ?", (time.time(), mid))
    db().commit()
    return jsonify({"ok": True, "trashed": True})


@app.post("/api/media/<mid>/restore")
def restore_media(mid: str):
    db().execute("UPDATE media SET trashed_at = NULL WHERE id = ?", (mid,))
    db().commit()
    return jsonify({"ok": True, "trashed": False})


def _batch_ids() -> list[str]:
    ids = _json_obj().get("ids")
    if not isinstance(ids, list):
        abort(400)
    return [str(i) for i in ids]


def _visible_ids(ids: list[str]) -> list[str]:
    """The ids among these the caller may act on: existing items that are
    public, or their own locked ones while their session is unlocked. Every
    route that takes ids from a body goes through here; the per-item routes
    are guarded by the auth hook instead."""
    seen: set[str] = set()
    uniq = list(dict.fromkeys(ids))
    for i in range(0, len(uniq), 500):
        chunk = uniq[i:i + 500]
        marks = ",".join("?" * len(chunk))
        for r in db().execute(f"SELECT id, private_to FROM media WHERE id IN ({marks})", chunk):
            if _can_see(r):
                seen.add(r["id"])
    return [i for i in ids if i in seen]


@app.post("/api/media/batch_trash")
def batch_trash():
    ids = _visible_ids(_batch_ids())
    now = time.time()
    cur = db().executemany(
        "UPDATE media SET trashed_at = ? WHERE id = ?", [(now, i) for i in ids],
    )
    db().commit()
    return jsonify({"ok": True, "count": cur.rowcount})


@app.post("/api/media/batch_restore")
def batch_restore():
    ids = _visible_ids(_batch_ids())
    cur = db().executemany(
        "UPDATE media SET trashed_at = NULL WHERE id = ?", [(i,) for i in ids],
    )
    db().commit()
    return jsonify({"ok": True, "count": cur.rowcount})


@app.post("/api/media/batch_delete")
def batch_delete():
    """Permanently delete items (file on disk + index row + thumbnail).
    Only items already in the trash are eligible, so a stray call can't
    destroy live library files."""
    deleted = sum(_delete_trashed(db(), mid) for mid in _visible_ids(_batch_ids()))
    return jsonify({"ok": True, "count": deleted})


@app.post("/api/media/<mid>/archive")
def archive_media(mid: str):
    cur = db().execute("SELECT archived FROM media WHERE id = ?", (mid,)).fetchone()
    if not cur:
        abort(404)
    new = 0 if cur["archived"] else 1
    db().execute("UPDATE media SET archived = ? WHERE id = ?", (new, mid))
    db().commit()
    return jsonify({"ok": True, "archived": bool(new)})


def _clean_dirname(s: str | None) -> str:
    s = "".join(ch for ch in (s or "") if ch.isprintable() and ch not in "/\\:*?\"<>|")
    return " ".join(s.split()).strip(". ")


def camera_dir_name(make: str | None, model: str | None) -> str | None:
    """The library's top-level folder for a camera: "samsung Galaxy Z Fold6",
    "Apple iPhone 13 mini", or just the model when it already starts with
    the make ("Canon EOS 5D Mark IV"). None when nothing is known."""
    make, model = _clean_dirname(make), _clean_dirname(model)
    if not make and not model:
        return None
    if make and model and model.lower().startswith(make.lower()):
        return model
    return " ".join(x for x in (make, model) if x)


def organized_dir(make: str | None, model: str | None, when: float | None) -> str | None:
    """Relative folder an item belongs in: "<camera>/<YYYY>/<MM-Mon>", the
    same scheme the recovered library uses; None when the camera is unknown."""
    label = camera_dir_name(make, model)
    if not label:
        return None
    t = time.localtime(when or time.time())
    return f"{label}/{t.tm_year}/{time.strftime('%m-%b', t)}"


def _inside_library(folder: Path) -> bool:
    """False for a folder that a link leads out of the library: a file put
    there would vanish from it (see _library_file)."""
    try:
        return folder.resolve().is_relative_to(MEDIA_ROOT.resolve())
    except (OSError, RuntimeError):
        return False


def _free_dest(dest_dir: Path, name: str) -> Path:
    dest = dest_dir / name
    i = 1
    while dest.exists():
        dest = dest_dir / f"{Path(name).stem}_{i}{Path(name).suffix}"
        i += 1
    return dest


@app.post("/api/upload")
def upload_media():
    """Multipart upload from clients. Files with a known camera (EXIF, or the
    uploading phone for EXIF-less files) are filed straight into the library's
    "<camera>/<YYYY>/<MM-Mon>/" scheme; the rest land in uploads/YYYY-MM-DD/.
    Everything is indexed immediately."""
    upload_dir = MEDIA_ROOT / "uploads" / time.strftime("%Y-%m-%d")
    staging = MEDIA_ROOT / "uploads" / ".incoming"   # hidden: the scanner skips it
    staging.mkdir(parents=True, exist_ok=True)
    saved = []
    # Collect every uploaded file, including multiple parts that share a field
    # name (MultiDict.values() would yield only the first per key).
    all_files = [f for key in request.files for f in request.files.getlist(key)]
    for f in all_files:
        if not f.filename:
            continue
        # Strip path components from filename, and leading dots: the
        # scanner skips hidden files, so ".x.jpg" would vanish from the
        # index on the next rescan while its file stayed on disk.
        sent_name = Path(f.filename).name
        safe_name = sent_name.lstrip(".")
        # Same name + byte size as something already in the library means the
        # phone is re-sending a file we have (reinstall, cleared app data,
        # second device with the same camera roll). Skip it instead of
        # minting IMG_0001_1.jpg copies.
        size_hint = _stream_size(f.stream)
        try:
            chash = quick_hash(f.stream, size_hint) if size_hint is not None else None
        except Exception:
            chash = None
        dup = _find_duplicate(safe_name, size_hint, chash)
        if dup is not None:
            # A backup client pre-flights through /api/upload/check, so a
            # duplicate arriving here means the check missed it: say why.
            row = db().execute("SELECT name, size, content_hash FROM media WHERE id = ?", (dup,)).fetchone()
            print(f"[upload] duplicate of {dup}: sent {safe_name} {size_hint}B hash={chash and chash[:12]} "
                  f"| stored {row['name']} {row['size']}B hash={(row['content_hash'] or '')[:12]}")
            saved.append({"id": dup, "name": sent_name, "indexed": True,
                          "duplicate": True})
            continue
        ext = Path(safe_name).suffix.lower()
        kind = classify(ext)
        if not kind:
            saved.append({"name": sent_name, "indexed": False, "reason": "unsupported_ext"})
            continue
        # Save to a hidden staging folder first: where the file belongs
        # depends on its EXIF, which needs the bytes on disk. The name is
        # unique per request: two uploads of IMG_1.jpg in the same
        # millisecond once shared one staging file.
        import uuid
        tmp = staging / f"{uuid.uuid4().hex}{ext}"
        try:
            f.save(tmp)
            exif = extract_exif(tmp, kind)
            taken = exif.get("taken_at")
            width = height = None
            if kind == "photo":
                try:
                    with Image.open(tmp) as im:
                        width, height = im.size
                except Exception:
                    pass
            else:
                width, height = exif.get("width"), exif.get("height")
            # Backup clients say which device and folder the file came from.
            # A file with no camera in its EXIF (a download, a WhatsApp image, a
            # screenshot) is filed under the phone it was backed up from, so the
            # Cameras view has somewhere to put it.
            device = (request.form.get("device") or "").strip()[:80] or None
            device_make = (request.form.get("device_make") or "").strip()[:40] or None
            folder = (request.form.get("folder") or "").strip()[:120] or None
            cam_make, cam_model = exif.get("make"), exif.get("model")
            if not cam_make and not cam_model and device:
                cam_make, cam_model = device_make, device
            # File it: into the library's camera/year/month scheme when the camera
            # is known, else into today's uploads folder (hidden from the browse
            # feeds until someone can say what it is).
            sub = organized_dir(cam_make, cam_model, taken)
            dest_dir = (MEDIA_ROOT / sub) if sub and _inside_library(MEDIA_ROOT / sub) else upload_dir
            dest_dir.mkdir(parents=True, exist_ok=True)
            # Check-and-store is atomic: the same photo sent twice at once (the
            # phone's backup and a web upload) is stored once, and two uploads
            # never pick the same free name.
            with _upload_lock:
                dup = _find_duplicate(safe_name, size_hint, chash)
                if dup is not None:
                    saved.append({"id": dup, "name": sent_name, "indexed": True, "duplicate": True})
                    continue
                dest = _free_dest(dest_dir, safe_name)
                _claim_path(db(), dest)
                tmp.rename(dest)
                mid = _index_upload(dest, kind, taken, width, height, exif, cam_make, cam_model,
                                    chash, device, folder)
        finally:
            tmp.unlink(missing_ok=True)       # no half-written file left behind
        # dest.name is the stored name (may carry a _1 suffix on a name clash).
        saved.append({"id": mid, "name": dest.name, "indexed": True, "kind": kind})
    return jsonify({"ok": True, "count": len(saved), "items": saved})


_upload_lock = threading.Lock()


def _index_upload(dest: Path, kind: str, taken, width, height, exif: dict,
                  cam_make, cam_model, chash, device, folder) -> str:
    """Index a stored upload, in the transaction _claim_path began; returns its id."""
    st = dest.stat()
    chash = chash or quick_hash_file(dest)
    was = _absent_match(db().execute(
        "SELECT * FROM absent_media WHERE path = ? ORDER BY rowid DESC", (str(dest),)).fetchall(), chash, st.st_size)
    if was is not None and not db().execute("SELECT 1 FROM media WHERE id = ?", (was["id"],)).fetchone():
        mid = was["id"]
    else:
        mid = free_id(db(), dest)
    rel = dest.relative_to(MEDIA_ROOT)
    album = rel.parts[0] if len(rel.parts) > 1 else "_root"
    db().execute(
        """INSERT INTO media
           (id, path, name, kind, ext, mime, size, mtime, taken_at, width, height, album,
            lat, lng, camera_make, camera_model, content_hash, codec, bitrate,
            source_device, source_folder, uploaded, added_at, edit_version)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,
                   COALESCE((SELECT edit_version FROM retired_ids WHERE id = ?),
                            (SELECT edit_version + 1 FROM media WHERE id = ?), 0))""",
        (
            mid, str(dest), dest.name, kind, dest.suffix.lower(),
            mimetypes.guess_type(dest.name)[0],
            st.st_size, st.st_mtime, taken, width, height, album,
            exif.get("lat"), exif.get("lng"), cam_make, cam_model,
            chash, exif.get("codec"), exif.get("bitrate"),
            device, folder,
            time.time(), mid, mid,
        ),
    )
    db().execute("DELETE FROM retired_ids WHERE id = ?", (mid,))
    if was is not None:      # the same photo, sent again: still locked, but out of the trash
        _restore_absent(db(), was, mid, onto_live_row=True)
    db().commit()
    invalidate_thumbs(mid)
    return mid


def _stream_size(stream) -> int | None:
    """Byte length of an uploaded part without consuming it (werkzeug spools
    parts to a seekable temp file / BytesIO)."""
    try:
        pos = stream.tell()
        stream.seek(0, 2)
        size = stream.tell()
        stream.seek(pos)
        return size
    except Exception:
        return None


def _find_duplicate(name: str, size: int | None, content_hash: str | None = None) -> str | None:
    """An existing item that is the same file. By content hash when we have
    one (any name, any folder); by name + size otherwise, which is also the
    fallback for rows the hash backfill has not reached yet. A name + size
    match whose stored hash differs from the incoming one is a different
    file that merely shares a name, and is not a duplicate."""
    if content_hash:
        r = db().execute(
            "SELECT id FROM media WHERE content_hash = ? AND trashed_at IS NULL LIMIT 1",
            (content_hash,)).fetchone()
        if r:
            return r["id"]
    if size is None:
        return None
    r = db().execute(
        "SELECT id, content_hash FROM media WHERE name = ? AND size = ? AND trashed_at IS NULL "
        "LIMIT 1", (name, size),
    ).fetchone()
    if not r:
        return None
    if content_hash and r["content_hash"] and r["content_hash"] != content_hash:
        return None
    return r["id"]


_organize_state = {"running": False, "moved": 0, "skipped": 0, "total": 0}


def organize_uploads() -> None:
    """Move files still in uploads/ that have a known camera into the
    library's "<camera>/<YYYY>/<MM-Mon>/" scheme, keeping their ids (and
    with them favorites, albums, faces, cached thumbs). Runs under the scan
    lock so a rescan cannot see a half-moved file."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    _organize_state.update(running=True, moved=0, skipped=0, total=0)
    try:
      with _scan_lock, _edit_lock, _upload_lock:
        # Read once nothing can move any more: a path in an older list may
        # hold another photo by now.
        rows = conn.execute(
            """SELECT id, path, name, camera_make, camera_model, taken_at, mtime FROM media
               WHERE album = 'uploads' AND (camera_make IS NOT NULL OR camera_model IS NOT NULL)"""
        ).fetchall()
        _organize_state["total"] = len(rows)
        for r in rows:
            sub = organized_dir(r["camera_make"], r["camera_model"], r["taken_at"] or r["mtime"])
            src = _library_file(r["path"])
            if not sub or src is None:
                _organize_state["skipped"] += 1
                continue
            dest_dir = MEDIA_ROOT / sub
            if not _inside_library(dest_dir):
                _organize_state["skipped"] += 1
                continue
            try:
                dest_dir.mkdir(parents=True, exist_ok=True)
                dest = _free_dest(dest_dir, src.name)
                _relocate(conn, r["id"], src, dest, sub.split("/")[0], uploaded=True)
            except (OSError, sqlite3.Error) as e:
                # A folder the server cannot write (ownership) or a move
                # across filesystems: leave the file where it is.
                if _organize_state["skipped"] < 5:
                    print(f"[organize] could not move {src}: {e}")
                _organize_state["skipped"] += 1
                continue
            _organize_state["moved"] += 1
            if _organize_state["moved"] % 500 == 0:
                print(f"[organize] {_organize_state['moved']}/{len(rows)}")
        conn.commit()
    finally:
        conn.close()
        _organize_state["running"] = False
    print(f"[organize] done: moved {_organize_state['moved']}, skipped {_organize_state['skipped']}")


@app.post("/api/media/move")
def move_media():
    """Move items into another folder album: the files go to
    "<album>/<YYYY>/<MM-Mon>/" (by capture date, like the rest of the
    library), ids stay the same, so favorites, albums, faces and cached
    thumbs follow. A new album name creates the folder."""
    ids = _batch_ids()
    album = _json_obj().get("album")
    target = _clean_dirname(album if isinstance(album, str) else None)
    if not target or target.lower() in ("uploads", "_root") or target.startswith("."):
        abort(400, "album must be a library folder name")
    u = current_user()
    moved, skipped = 0, 0
    # Not while a file is being rewritten (the edit would land on the old path),
    # nor while an upload picks a free name (both could pick the same one).
    # Lock order everywhere: scan, edit, upload.
    with _scan_lock, _edit_lock, _upload_lock:
        for mid in ids:
            r = db().execute("SELECT id, path, taken_at, mtime, private_to FROM media WHERE id = ?", (mid,)).fetchone()
            if not r or (r["private_to"] is not None and not (u and r["private_to"] == u["id"])):
                skipped += 1
                continue
            src = _library_file(r["path"])
            if src is None:
                skipped += 1
                continue
            t = time.localtime(r["taken_at"] or r["mtime"] or time.time())
            dest_dir = MEDIA_ROOT / target / str(t.tm_year) / time.strftime("%m-%b", t)
            if not _inside_library(dest_dir):
                skipped += 1
                continue
            try:
                dest_dir.mkdir(parents=True, exist_ok=True)
                dest = _free_dest(dest_dir, src.name)
                if dest.parent == src.parent:
                    skipped += 1
                    continue
                _relocate(db(), mid, src, dest, target)
            except (OSError, sqlite3.Error) as e:
                print(f"[move] could not move {src}: {e}")
                skipped += 1
                continue
            moved += 1
    return jsonify({"ok": True, "moved": moved, "skipped": skipped, "album": target})


@app.post("/api/uploads/organize")
def organize_uploads_endpoint():
    """Start the one-off move of already-uploaded files into the camera
    scheme (background). GET the same path for progress."""
    if not _organize_state["running"]:
        threading.Thread(target=organize_uploads, daemon=True, name="organize").start()
    return jsonify({"ok": True, **_organize_state})


@app.get("/api/uploads/organize")
def organize_status():
    return jsonify(_organize_state)


@app.post("/api/upload/check")
def upload_check():
    """Pre-flight for backup clients: which of these files are already in
    the library? Each entry is {name, size, hash?}; with a hash (quick_hash,
    computed on the phone) the match is by content regardless of name, else
    by name + size. Lets a phone skip files it has sent before without
    moving a byte, so a reinstall doesn't re-send the camera roll."""
    body = _json_obj()
    files = body.get("files") or []
    if not isinstance(files, list) or len(files) > 500:
        return jsonify({"ok": False, "error": "files must be a list of <=500"}), 400
    out = []
    for f in files:
        try:
            h = f.get("hash")
            h = str(h) if h else None
            name = Path(str(f.get("name", ""))).name
            dup = _find_duplicate(name, int(f.get("size")), h)
            if dup is None and LOG_REQUESTS:
                # Diagnostic: a miss for a name the library knows, with what
                # differed (size, hash), so a client-side hashing bug shows up.
                near = db().execute(
                    "SELECT size, content_hash FROM media WHERE name = ? AND trashed_at IS NULL LIMIT 1",
                    (name,)).fetchone()
                if near:
                    print(f"[check] miss {name}: sent {f.get('size')}B hash={(h or '')[:12] or None} "
                          f"| library has {near['size']}B hash={(near['content_hash'] or '')[:12]}")
        except (TypeError, ValueError, AttributeError):
            dup = None
        out.append(dup)
    return jsonify({"ok": True, "ids": out, "exists": [d is not None for d in out]})


# ---------- Locations / Map ----------


@app.get("/api/locations")
def list_locations():
    """All media that have GPS, with id+thumb-friendly fields. Used by map view."""
    rows = db().execute(
        """SELECT id, name, kind, lat, lng, taken_at, album
           FROM media
           WHERE lat IS NOT NULL AND lng IS NOT NULL AND private_to IS NULL
             AND trashed_at IS NULL"""
    ).fetchall()
    return jsonify([dict(r) for r in rows])


@app.get("/api/media_near")
def media_near():
    """Photos within `radius_km` of (lat, lng)."""
    lat = _float_arg("lat")
    lng = _float_arg("lng")
    radius_km = _float_arg("radius_km", 1.0)
    # Bounding box quick-filter, then Haversine inside Python for accuracy.
    deg = radius_km / 111.0  # ~111 km / degree
    rows = db().execute(
        """SELECT id,name,kind,ext,mime,size,taken_at,width,height,album,lat,lng,edit_version
           FROM media
           WHERE trashed_at IS NULL AND private_to IS NULL
             AND lat BETWEEN ? AND ?
             AND lng BETWEEN ? AND ?""",
        (lat - deg, lat + deg, lng - deg, lng + deg),
    ).fetchall()
    import math

    def hav(a, b, c, d):
        r = 6371.0
        a1, a2 = math.radians(a), math.radians(c)
        d1 = math.radians(c - a)
        d2 = math.radians(d - b)
        h = math.sin(d1 / 2) ** 2 + math.cos(a1) * math.cos(a2) * math.sin(d2 / 2) ** 2
        return 2 * r * math.asin(math.sqrt(h))

    out = []
    for r in rows:
        d = hav(lat, lng, r["lat"], r["lng"])
        if d <= radius_km:
            row = dict(r)
            row["distance_km"] = round(d, 3)
            out.append(row)
    out.sort(key=lambda x: x["distance_km"])
    return jsonify({"items": out, "total": len(out)})


# ---------- Share tokens ----------


@app.post("/api/media/<mid>/share")
def create_share(mid: str):
    """Generate (or return existing) public share token for a media item."""
    import secrets

    r = db().execute("SELECT share_token, private_to FROM media WHERE id = ?", (mid,)).fetchone()
    if not r:
        abort(404)
    if r["private_to"] is not None:
        abort(403, "a locked item cannot be shared")
    token = r["share_token"] or secrets.token_urlsafe(12)
    if not r["share_token"]:
        db().execute("UPDATE media SET share_token = ? WHERE id = ?", (token, mid))
        db().commit()
    return jsonify({"ok": True, "token": token})


@app.delete("/api/media/<mid>/share")
def revoke_share(mid: str):
    db().execute("UPDATE media SET share_token = NULL WHERE id = ?", (mid,))
    db().commit()
    return jsonify({"ok": True})


@app.get("/s/<token>")
def share_view(token: str):
    """Public viewer for a shared media item — no auth, by token only."""
    r = db().execute(
        "SELECT id, name, kind, ext, mime FROM media WHERE share_token = ? AND private_to IS NULL",
        (token,),
    ).fetchone()
    if not r:
        abort(404)
    # The name is whatever the uploader called the file: escape it, it lands
    # in a public page on the library's own origin.
    name = escape(r["name"])
    safe_tok = escape(token)
    if r["kind"] == "video":
        body_html = f'<video controls autoplay src="/s/{safe_tok}/file" aria-label="{name}"></video>'
    else:
        body_html = f'<img src="/s/{safe_tok}/file" alt="{name}" />'
    return (
        f"""<!doctype html><meta charset=utf-8>
<title>{name}</title>
<style>body{{margin:0;background:#000;display:flex;align-items:center;justify-content:center;min-height:100vh}}
img,video{{max-width:100vw;max-height:100vh;object-fit:contain}}</style>
{body_html}""",
        200,
        {"Content-Type": "text/html", "Content-Security-Policy": "default-src 'self'; style-src 'unsafe-inline'"},
    )


@app.get("/s/<token>/file")
def share_file(token: str):
    r = db().execute(
        "SELECT id, path, kind, ext, mime FROM media WHERE share_token = ? AND private_to IS NULL",
        (token,),
    ).fetchone()
    if not r:
        abort(404)
    p = _library_file(r["path"])
    if p is None:
        abort(404)
    if r["ext"] in (".heic", ".heif"):
        return _send_as_jpeg(p)
    if r["kind"] == "video":
        return serve_with_range(p, r["mime"])
    return send_file(p, mimetype=r["mime"], conditional=True, download_name=_download_name(p))


def _shared_album(token: str) -> sqlite3.Row:
    r = db().execute("SELECT id, name FROM albums WHERE share_token = ? AND private_to IS NULL", (token,)).fetchone()
    if not r:
        abort(404)
    return r


def _shared_album_item(token: str, mid: str) -> sqlite3.Row:
    """The media row only if it belongs to the album behind this token, so a
    link to one album never exposes anything outside it."""
    a = _shared_album(token)
    r = db().execute(
        """SELECT m.* FROM media m JOIN album_media am ON am.media_id = m.id
           WHERE am.album_id = ? AND m.id = ? AND m.trashed_at IS NULL AND m.private_to IS NULL""",
        (a["id"], mid)).fetchone()
    if not r:
        abort(404)
    return r


@app.get("/s/a/<token>")
def share_album_view(token: str):
    """Public album page — no auth, by token only. Thumbs open the original."""
    a = _shared_album(token)
    rows = db().execute(
        """SELECT m.id, m.name, m.kind FROM album_media am JOIN media m ON m.id = am.media_id
           WHERE am.album_id = ? AND m.trashed_at IS NULL AND m.private_to IS NULL
           ORDER BY COALESCE(m.taken_at, m.mtime) DESC""", (a["id"],)).fetchall()
    tiles = "".join(
        f'<a href="/s/a/{token}/file/{r["id"]}" target="_blank" title="{escape(r["name"])}">'
        f'<img loading="lazy" src="/s/a/{token}/thumb/{r["id"]}" alt="{escape(r["name"])}">'
        f'{"<span>▷</span>" if r["kind"] == "video" else ""}</a>'
        for r in rows)
    return (
        f"""<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>{escape(a['name'])}</title>
<style>body{{margin:0;background:#0f0f11;color:#eee;font:15px system-ui,sans-serif}}
h1{{font-size:20px;margin:18px 16px 4px}} p{{margin:0 16px 14px;color:#9a9aa2}}
.g{{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:4px;padding:0 4px 24px}}
.g a{{position:relative;display:block;aspect-ratio:1;background:#1a1a1c;overflow:hidden}}
.g img{{width:100%;height:100%;object-fit:cover;display:block}}
.g span{{position:absolute;right:6px;bottom:4px;font-size:14px;text-shadow:0 0 4px #000}}</style>
<h1>{escape(a['name'])}</h1><p>{len(rows)} items</p><div class=g>{tiles}</div>""",
        200, {"Content-Type": "text/html"})


@app.get("/s/a/<token>/thumb/<mid>")
def share_album_thumb(token: str, mid: str):
    r = _shared_album_item(token, mid)
    p = ensure_thumb(r)
    if not p:
        return send_file(io.BytesIO(_placeholder_thumb()), mimetype="image/jpeg", max_age=THUMB_MAX_AGE_PLAIN)
    return send_file(p, mimetype="image/jpeg", conditional=True, max_age=THUMB_MAX_AGE_PLAIN)


@app.get("/s/a/<token>/file/<mid>")
def share_album_file(token: str, mid: str):
    r = _shared_album_item(token, mid)
    p = _library_file(r["path"])
    if p is None:
        abort(404)
    if r["ext"] in (".heic", ".heif"):
        return _send_as_jpeg(p)
    if r["kind"] == "video":
        return serve_with_range(p, r["mime"])
    return send_file(p, mimetype=r["mime"], conditional=True, download_name=_download_name(p))


# ---------- Editor ----------



def _edit_version(mid: str) -> int:
    """Current edit_version of a row, so mutating endpoints can hand the
    client the exact value instead of making it guess with +1."""
    r = db().execute("SELECT edit_version FROM media WHERE id = ?", (mid,)).fetchone()
    return int(r[0] or 0) if r else 0

# Edits read the file, back it up and replace it: two at once would take the
# first one's result for the original.
_edit_lock = threading.Lock()


def _one_edit_at_a_time(fn):
    @functools.wraps(fn)
    def locked(*args, **kwargs):
        with _edit_lock:
            return fn(*args, **kwargs)
    return locked


def _exif_upright(im: Image.Image) -> bytes | None:
    """Return EXIF bytes with Orientation reset to 1 (normal) after pixels
    have been physically transposed/rotated, so viewers never rotate twice.
    `im` keeps its own value: exif_transpose still has to read it."""
    try:
        ex = im.getexif()
        if not ex:
            return None
        orientation = ex.get(0x0112)
        if orientation is None:
            return ex.tobytes()
        ex[0x0112] = 1
        try:
            return ex.tobytes()
        finally:
            ex[0x0112] = orientation
    except Exception:
        return None


def _atomic_save_image(im: Image.Image, dst: Path, **save_kwargs) -> None:
    tmp = dst.with_name(f".{dst.stem}.{threading.get_ident()}.tmp{dst.suffix}")
    try:
        im.save(tmp, **save_kwargs)
        os.replace(tmp, dst)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _originals_dir() -> Path:
    d = CACHE_DIR / "originals"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _find_original_backup(mid: str) -> Path | None:
    d = CACHE_DIR / "originals"
    if not d.exists():
        return None
    for p in d.glob(f"{mid}.*"):
        if p.is_file():
            return p
    return None


def _live_backup(row) -> Path | None:
    """The backup of this photo's original, if its file is still what our last
    edit wrote. Otherwise the file was replaced since, and the backup is of
    another picture: reverting to it would destroy the current one."""
    p = _find_original_backup(row["id"])
    if p is None or not row["edited_hash"]:
        return None
    try:
        return p if quick_hash_file(Path(row["path"])) == row["edited_hash"] else None
    except OSError:
        return None


def _set_aside_backup(mid: str) -> None:
    """Keep a backup that no longer belongs to `mid`, out of the way."""
    p = _find_original_backup(mid)
    if p is None:
        return
    d = _originals_dir() / "stale"
    d.mkdir(exist_ok=True)
    try:
        p.rename(d / f"{p.stem}-{time.time_ns()}{p.suffix}")
    except OSError as e:
        print(f"[originals] could not set aside {p}: {e}")


def _backup_original_once(row) -> Path:
    """Snapshot the untouched original file before the first destructive edit
    so the user can always Revert to Original."""
    mid, src = row["id"], Path(row["path"])
    existing = _live_backup(row)
    if existing is not None:
        return existing
    _set_aside_backup(mid)
    dst = _originals_dir() / f"{mid}{src.suffix.lower() or '.jpg'}"
    tmp = dst.with_name(f".{dst.name}.{threading.get_ident()}.tmp")
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    return dst


def _remove_original_backup(mid: str) -> None:
    p = _find_original_backup(mid)
    if p is not None:
        try:
            p.unlink()
        except OSError:
            pass


def _apply_warmth(im: Image.Image, warmth: float) -> Image.Image:
    """Color temperature shift: warmth in [-1, 1] (+ warmer/amber, - cooler/blue)."""
    w = max(-1.0, min(1.0, float(warmth)))
    if abs(w) < 1e-3:
        return im
    r_shift = int(round(w * 28))
    g_shift = int(round(w * 6))
    b_shift = int(round(-w * 28))
    r_lut = [max(0, min(255, i + r_shift)) for i in range(256)]
    g_lut = [max(0, min(255, i + g_shift)) for i in range(256)]
    b_lut = [max(0, min(255, i + b_shift)) for i in range(256)]
    return im.point(r_lut + g_lut + b_lut)


def _apply_vignette(im: Image.Image, strength: float) -> Image.Image:
    """Subtle radial edge darkening: strength in [0, 1]."""
    s = max(0.0, min(1.0, float(strength)))
    if s < 1e-3:
        return im
    import math

    side = 192
    half = (side - 1) / 2.0
    vals = bytearray(side * side)
    for y in range(side):
        dy = (y - half) / half
        for x in range(side):
            dx = (x - half) / half
            dist = math.sqrt(dx * dx + dy * dy) / math.sqrt(2.0)
            # Smooth falloff from center (keep 255) to corners
            fade = max(0.0, (dist - 0.35) / 0.65)
            alpha = int(round(255 * (1.0 - s * 0.72 * (fade * fade))))
            vals[y * side + x] = max(0, min(255, alpha))
    mask = Image.frombytes("L", (side, side), bytes(vals)).resize(im.size, Image.BILINEAR)
    dark = Image.new("RGB", im.size, (0, 0, 0))
    return Image.composite(im, dark, mask)


def _apply_portrait_blur(im: Image.Image, strength: float) -> Image.Image:
    """Local AI background bokeh using rembg segmentation."""
    from PIL import ImageFilter

    s = max(0.0, min(1.0, float(strength)))
    if s < 1e-3:
        return im
    matte = _person_matte(im)
    radius = max(2.0, s * max(im.size) * 0.018)
    blurred = im.filter(ImageFilter.GaussianBlur(radius=radius))
    return Image.composite(im, blurred, matte)


def _edit_factor(body: dict, key: str, lo: float = 0, hi: float = 10) -> float | None:
    """An edit setting: a finite number in lo..hi; None when it was not sent."""
    v = body.get(key)
    if v is None:
        return None
    try:
        if isinstance(v, bool):
            raise ValueError
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        abort(400, f"{key} must be a number")
    if not lo <= f <= hi:            # also refuses NaN
        abort(400, f"{key} must be between {lo} and {hi}")
    return f


def _edit_box(body: dict, key: str) -> list[float] | None:
    """A crop box: four finite numbers with x1 < x2 and y1 < y2."""
    box = body.get(key)
    if box is None:
        return None
    if (not isinstance(box, list) or len(box) != 4
            or any(isinstance(c, bool) or not isinstance(c, (int, float)) or not abs(c) < 1e9 for c in box)):
        abort(400, f"{key} must be [x1, y1, x2, y2]")
    if box[2] <= box[0] or box[3] <= box[1]:
        abort(400, "crop box is empty")
    return box


@app.post("/api/media/<mid>/edit")
@_one_edit_at_a_time
def edit_media(mid: str):
    """Non-destructive-backed photo editor (auto-backs up untouched original
    before first in-place save, or saves a copy with save_copy=true).
    Body JSON params:
      brightness:    float 0..2 (1=no change)
      contrast:      float 0..2
      saturation:    float 0..2
      sharpness:     float 0..2
      warmth:        float -1..1 (0=no change)
      vignette:      float 0..1  (0=no change)
      portrait_blur: float 0..1  (0=no change; uses local rembg)
      rotate:        int 0|90|180|270|-90
      auto_enhance:  bool
      crop:          [x1,y1,x2,y2] (in image pixels) — optional
      crop_norm:     [x1,y1,x2,y2] as fractions 0..1 of the upright image
      save_copy:     bool (save as a new file without modifying the original)
    """
    from PIL import ImageEnhance, ImageOps as PIO
    from werkzeug.exceptions import HTTPException

    r = db().execute("SELECT * FROM media WHERE id = ?", (mid,)).fetchone()
    if not r:
        abort(404)
    if r["kind"] != "photo":
        abort(400, "edit only supports photos")
    src = _library_file(r["path"])
    if src is None:
        abort(404)
    # Everything is validated before the file is opened: a bad request must
    # leave the photo exactly as it was.
    body = _json_obj()
    save_copy = bool(body.get("save_copy"))
    factors = {k: _edit_factor(body, k) for k in ("brightness", "contrast", "saturation", "sharpness")}
    warmth = _edit_factor(body, "warmth", -1, 1)
    vignette = _edit_factor(body, "vignette", 0, 1)
    portrait_blur = _edit_factor(body, "portrait_blur", 0, 1)
    rot = int(_edit_factor(body, "rotate", -360, 360) or 0) % 360
    if rot not in (0, 90, 180, 270):
        abort(400, "rotate must be 0, 90, 180, 270 or -90")
    crop = _edit_box(body, "crop")
    norm = _edit_box(body, "crop_norm")
    try:
        with Image.open(src) as im:
            exif = _exif_upright(im)
            im = PIO.exif_transpose(im)
            if im.mode != "RGB":
                im = im.convert("RGB")
            if rot:
                im = im.rotate(-rot, expand=True)
            box = [v * (im.width, im.height)[i % 2] for i, v in enumerate(norm)] if norm else crop
            if box:
                w, h = im.size
                x1, y1 = max(0, round(box[0])), max(0, round(box[1]))
                x2, y2 = min(w, round(box[2])), min(h, round(box[3]))
                if x2 <= x1 or y2 <= y1:
                    abort(400, "crop box is outside the photo")
                im = im.crop((x1, y1, x2, y2))
            if body.get("auto_enhance"):
                im = PIO.autocontrast(im, cutoff=1)
                im = ImageEnhance.Sharpness(im).enhance(1.2)
            for key, factor_cls in (
                ("brightness", ImageEnhance.Brightness),
                ("contrast", ImageEnhance.Contrast),
                ("saturation", ImageEnhance.Color),
                ("sharpness", ImageEnhance.Sharpness),
            ):
                v = factors[key]
                if v is not None and v != 1.0:
                    im = factor_cls(im).enhance(v)
            if warmth:
                im = _apply_warmth(im, warmth)
            if vignette:
                im = _apply_vignette(im, vignette)
            if portrait_blur:
                try:
                    im = _apply_portrait_blur(im, portrait_blur)
                except Exception as pe:
                    print(f"[edit] portrait_blur unavailable: {pe}")
                    abort(503, "portrait blur unavailable (pip install rembg)")
            out_ext = ".jpg" if src.suffix.lower() in (".heic", ".heif") else src.suffix.lower()
            save_kwargs: dict = {}
            if exif and out_ext in (".jpg", ".jpeg", ".png", ".webp"):
                save_kwargs["exif"] = exif
            if out_ext in (".jpg", ".jpeg"):
                save_kwargs["quality"] = 92
                save_kwargs["subsampling"] = 0
            new_w, new_h = im.size
            if save_copy:
                with _upload_lock:            # nobody else picks this free name
                    dst = _free_dest(src.parent, f"{src.stem}_edited{out_ext}")
                    _claim_path(db(), dst)
                    db().commit()
                    _atomic_save_image(im, dst, **save_kwargs)
                st = dst.stat()
                new_mid = free_id(db(), dst)
                mime = mimetypes.guess_type(dst.name)[0]
                rel = dst.relative_to(MEDIA_ROOT)
                album = rel.parts[0] if len(rel.parts) > 1 else "_root"
                db().execute(
                    # A scan may have indexed the new file already.
                    """INSERT INTO media
                       (id, path, name, kind, ext, mime, size, mtime, taken_at, width, height, album,
                        lat, lng, camera_make, camera_model, content_hash, private_to, added_at, edit_version)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,
                               COALESCE((SELECT edit_version FROM retired_ids WHERE id = ?), 0))
                       ON CONFLICT(path) DO UPDATE SET
                        private_to = excluded.private_to, taken_at = excluded.taken_at""",
                    (
                        new_mid, str(dst), dst.name, "photo", out_ext, mime,
                        st.st_size, st.st_mtime, r["taken_at"], new_w, new_h, album,
                        r["lat"], r["lng"], r["camera_make"], r["camera_model"],
                        quick_hash_file(dst), r["private_to"], time.time(), new_mid,
                    ),
                )
                db().execute("DELETE FROM retired_ids WHERE id = ?", (new_mid,))
                db().commit()
                invalidate_thumbs(new_mid)
                return jsonify({"ok": True, "id": new_mid, "name": dst.name,
                                "width": new_w, "height": new_h, "edit_version": _edit_version(new_mid), "copy": True})
            _backup_original_once(r)
            _atomic_save_image(im, src, **save_kwargs)
        invalidate_thumbs(mid)
        st = src.stat()
        new_hash = quick_hash_file(src)
        # Bump edit_version so clients can bust their cached image
        db().execute(
            "UPDATE media SET width = ?, height = ?, size = ?, mtime = ?, content_hash = ?, edited_hash = ?, edit_version = edit_version + 1 WHERE id = ?",
            (new_w, new_h, st.st_size, st.st_mtime, new_hash, new_hash, mid),
        )
        db().commit()
        return jsonify({"ok": True, "width": new_w, "height": new_h,
                        "edit_version": _edit_version(mid), "has_original": True})
    except HTTPException:
        raise
    except Exception as e:
        print(f"[edit] failed: {e}")
        abort(500, "edit failed")


@app.post("/api/media/<mid>/revert")
@_one_edit_at_a_time
def revert_media(mid: str):
    """Restore a previously edited/rotated photo from its untouched original
    backup in cache/originals/."""
    r = db().execute("SELECT * FROM media WHERE id = ?", (mid,)).fetchone()
    if not r:
        abort(404)
    if r["kind"] != "photo":
        abort(400, "revert only supports photos")
    src = Path(r["path"])
    backup = _live_backup(r)
    if backup is None:
        abort(404, "no original backup for this photo")
    try:
        tmp = src.with_name(f".{src.stem}.{threading.get_ident()}.revert{src.suffix}")
        shutil.copy2(backup, tmp)
        os.replace(tmp, src)
        with Image.open(src) as im:
            im = ImageOps.exif_transpose(im)
            new_w, new_h = im.size
        invalidate_thumbs(mid)
        st = src.stat()
        db().execute(
            "UPDATE media SET width = ?, height = ?, size = ?, mtime = ?, content_hash = ?, edited_hash = NULL, edit_version = edit_version + 1 WHERE id = ?",
            (new_w, new_h, st.st_size, st.st_mtime, quick_hash_file(src), mid),
        )
        db().commit()
        backup.unlink(missing_ok=True)  # only once the original is back in place
        return jsonify({"ok": True, "width": new_w, "height": new_h,
                        "edit_version": _edit_version(mid), "has_original": False})
    except Exception as e:
        print(f"[revert] failed: {e}")
        abort(500, "revert failed")


@app.post("/api/media/<mid>/rotate")
@_one_edit_at_a_time
def rotate_media(mid: str):
    """Lossless-ish rotation: PIL re-encode with EXIF preserved. Updates the
    original file, invalidates cached thumb, updates width/height in index."""
    r = db().execute("SELECT * FROM media WHERE id = ?", (mid,)).fetchone()
    if not r:
        abort(404)
    if r["kind"] != "photo":
        abort(400, "rotation only supported for photos")
    raw = request.args.get("degrees")
    if raw is None:
        raw = _json_obj().get("degrees", 90)
    try:
        if isinstance(raw, bool):
            raise ValueError
        deg = int(raw)
    except (TypeError, ValueError):
        abort(400, "degrees must be 90, 180, 270, or -90")
    if deg not in (90, 180, 270, -90):
        abort(400, "degrees must be 90, 180, 270, or -90")
    src = _library_file(r["path"])
    if src is None:
        abort(404)
    try:
        with Image.open(src) as im:
            exif = _exif_upright(im)
            im = ImageOps.exif_transpose(im)
            rotated = im.rotate(-deg, expand=True)  # PIL rotates CCW; negate for clockwise
            save_kwargs: dict = {}
            if exif and src.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"):
                save_kwargs["exif"] = exif
            if src.suffix.lower() in (".jpg", ".jpeg"):
                save_kwargs["quality"] = 95
                save_kwargs["subsampling"] = 0
            _backup_original_once(r)
            _atomic_save_image(rotated, src, **save_kwargs)
            new_w, new_h = rotated.size
        invalidate_thumbs(mid)
        st = src.stat()
        new_hash = quick_hash_file(src)
        # Bump edit_version exactly like edit_media: clients key the immutably
        # cached thumb URL on it, so without the bump every grid would keep
        # showing the pre-rotation tile until the browser cache expired.
        db().execute(
            "UPDATE media SET width = ?, height = ?, size = ?, mtime = ?, content_hash = ?, edited_hash = ?, edit_version = edit_version + 1 WHERE id = ?",
            (new_w, new_h, st.st_size, st.st_mtime, new_hash, new_hash, mid),
        )
        db().commit()
        return jsonify({"ok": True, "width": new_w, "height": new_h,
                        "edit_version": _edit_version(mid), "has_original": True})
    except Exception as e:
        print(f"[rotate] failed: {e}")
        abort(500, "rotate failed")


@app.post("/api/media/<mid>/favorite")
def toggle_favorite(mid: str):
    # Delete first: it takes the write lock, so a second tap waits for this
    # one instead of both reading "not a favourite" and both inserting.
    if db().execute("DELETE FROM favorites WHERE media_id = ?", (mid,)).rowcount:
        favorited = False
    else:
        db().execute(
            "INSERT OR IGNORE INTO favorites (media_id, created_at) VALUES (?, ?)",
            (mid, time.time()),
        )
        favorited = True
    db().commit()
    return jsonify({"ok": True, "favorite": favorited})


@app.get("/api/albums")
def list_albums():
    # Most-recent item per album doubles as the album cover thumbnail.
    # One pass with window functions; a correlated "newest per group"
    # subquery re-scanned the table once per album.
    rows = db().execute(
        """WITH t AS (
             SELECT id, album,
                    ROW_NUMBER() OVER (PARTITION BY album
                                       ORDER BY COALESCE(taken_at, mtime) DESC) AS rn,
                    COUNT(*) OVER (PARTITION BY album) AS count
             FROM media WHERE trashed_at IS NULL AND private_to IS NULL)
           SELECT album, count, id AS cover FROM t WHERE rn = 1 ORDER BY album"""
    ).fetchall()
    out = [dict(r) for r in rows]
    # Phone folders: uploads grouped by the folder they came from on the
    # device (Camera, WhatsApp Images, ...). Opened with
    # /api/media?album=uploads&folder=<folder>.
    folders = db().execute(
        """WITH t AS (
             SELECT id, source_folder, source_device,
                    ROW_NUMBER() OVER (PARTITION BY source_folder
                                       ORDER BY COALESCE(taken_at, mtime) DESC) AS rn,
                    COUNT(*) OVER (PARTITION BY source_folder) AS count
             FROM media
             WHERE uploaded = 1 AND source_folder IS NOT NULL AND trashed_at IS NULL AND private_to IS NULL)
           SELECT source_folder AS folder, source_device AS device, count, id AS cover
           FROM t WHERE rn = 1 ORDER BY count DESC"""
    ).fetchall()
    out += [{"album": "uploads", **dict(r)} for r in folders]
    return jsonify(out)


# Every list a client can open in a viewer carries the same fields as
# /api/media: the phone viewers show favourite/archive state from the item
# they were given and toggle it on tap, so a missing field reads as "off"
# and the tap undoes it. Use with LEFT JOIN favorites fav ON fav.media_id = m.id.
_VIEWER_COLS = (
    "m.id, m.name, m.kind, m.ext, m.mime, m.size, m.taken_at, m.width, m.height, m.album, "
    "m.trashed_at, m.archived, m.edit_version, m.added_at, "
    "CASE WHEN fav.media_id IS NULL THEN 0 ELSE 1 END AS favorite"
)


# ---------- Manual albums ----------
# A named set of media ids, independent of the folder an item lives in
# (folder albums above are derived from MEDIA_ROOT and read-only).

_ALBUM_ITEM_COLS = (
    "m.id, m.name, m.kind, m.ext, m.mime, m.size, m.taken_at, m.width, m.height, "
    "m.album, m.edit_version, m.trashed_at, m.archived, m.added_at, am.added_at AS album_added_at, "
    "CASE WHEN f.media_id IS NULL THEN 0 ELSE 1 END AS favorite"
)


def _album_member_clause(private_to) -> str:
    """Which members an album shows: public ones, plus the owner's locked
    ones when the album itself is locked (its members were locked with it)."""
    return "m.private_to IS NULL" if private_to is None else f"(m.private_to IS NULL OR m.private_to = {int(private_to)})"


def _album_row(aid: int) -> dict | None:
    """The album, or None when it does not exist or is locked by someone
    else. The owner always gets their locked albums back (so they show as
    a black tile with a lock); while the session is locked the cover is
    withheld and `sealed` says the contents need the password."""
    r = db().execute("SELECT * FROM albums WHERE id = ?", (aid,)).fetchone()
    if not r:
        return None
    u = current_user()
    mine_locked = r["private_to"] is not None and u is not None and r["private_to"] == u["id"] and u["role"] == "admin"
    if not _can_see(r) and not mine_locked:
        return None
    d = dict(r)
    vis = _album_member_clause(d.get("private_to"))
    d["locked"] = d.get("private_to") is not None
    d["sealed"] = d["locked"] and not session_unlocked()
    if d["sealed"]:
        d["count"] = db().execute(
            f"""SELECT COUNT(*) FROM album_media am JOIN media m ON m.id = am.media_id
                WHERE am.album_id = ? AND m.trashed_at IS NULL AND {vis}""", (aid,)).fetchone()[0]
        d["cover"] = None
        return d
    d["count"] = db().execute(
        f"""SELECT COUNT(*) FROM album_media am JOIN media m ON m.id = am.media_id
            WHERE am.album_id = ? AND m.trashed_at IS NULL AND {vis}""", (aid,)).fetchone()[0]
    # The chosen cover, if it is still a live member; else the newest member.
    cover = None
    if d.get("cover_id"):
        cover = db().execute(
            f"""SELECT m.id FROM album_media am JOIN media m ON m.id = am.media_id
                WHERE am.album_id = ? AND am.media_id = ? AND m.trashed_at IS NULL AND {vis}""",
            (aid, d["cover_id"])).fetchone()
    if cover is None:
        cover = db().execute(
            f"""SELECT m.id FROM album_media am JOIN media m ON m.id = am.media_id
                WHERE am.album_id = ? AND m.trashed_at IS NULL AND {vis}
                ORDER BY COALESCE(m.taken_at, m.mtime) DESC LIMIT 1""", (aid,)).fetchone()
    d["cover"] = cover["id"] if cover else None
    return d


def _touch_album(aid: int) -> None:
    db().execute("UPDATE albums SET updated_at = ? WHERE id = ?", (time.time(), aid))


@app.get("/api/user_albums")
def list_user_albums():
    """All manual albums, most recently changed first. With ?media_id=<id>
    each album also says whether that item is in it (for an add-to-album
    picker)."""
    mid = request.args.get("media_id")
    out = []
    for r in db().execute("SELECT id FROM albums ORDER BY updated_at DESC").fetchall():
        d = _album_row(r["id"])
        if d is None:   # locked by someone else, or by me while locked
            continue
        if mid:
            d["contains"] = db().execute(
                "SELECT 1 FROM album_media WHERE album_id = ? AND media_id = ?",
                (r["id"], mid)).fetchone() is not None
        out.append(d)
    return jsonify(out)


def _album_name_from_body(body: dict) -> str:
    name = _str_field(body, "name").strip()
    if not name:
        abort(400, "name required")
    return name[:120]


@app.post("/api/user_albums")
def create_user_album():
    body = _json_obj()
    name = _album_name_from_body(body)
    media_ids = body.get("media_ids") or []
    if not isinstance(media_ids, list):
        abort(400, "media_ids must be a list")
    now = time.time()
    cur = db().execute(
        "INSERT INTO albums (name, created_at, updated_at) VALUES (?, ?, ?)", (name, now, now))
    aid = cur.lastrowid
    ids = _visible_ids([str(i) for i in media_ids if i])
    if ids:
        db().executemany(
            "INSERT OR IGNORE INTO album_media (album_id, media_id, added_at) "
            "SELECT ?, id, ? FROM media WHERE id = ? AND private_to IS NULL", [(aid, now, i) for i in ids])
    db().commit()
    return jsonify({"ok": True, "album": _album_row(aid)})


@app.get("/api/user_albums/<int:aid>")
def get_user_album(aid: int):
    d = _album_row(aid)
    if not d:
        abort(404)
    return jsonify(d)


@app.post("/api/user_albums/<int:aid>")
def update_user_album(aid: int):
    """Rename and/or pick a cover (which must be a member)."""
    if not _album_row(aid):
        abort(404)
    body = _json_obj()
    if "name" in body:
        db().execute("UPDATE albums SET name = ? WHERE id = ?", (_album_name_from_body(body), aid))
    if "cover_id" in body:
        cid = body.get("cover_id")
        if cid is not None and not isinstance(cid, str):
            abort(400, "cover_id must be a string")
        if cid is not None and db().execute(
                "SELECT 1 FROM album_media WHERE album_id = ? AND media_id = ?",
                (aid, cid)).fetchone() is None:
            abort(400, "cover must be an item in the album")
        db().execute("UPDATE albums SET cover_id = ? WHERE id = ?", (cid, aid))
    _touch_album(aid)
    db().commit()
    return jsonify({"ok": True, "album": _album_row(aid)})


@app.delete("/api/user_albums/<int:aid>")
def delete_user_album(aid: int):
    """Deletes the album only; the photos stay where they are."""
    a = _album_row(aid)
    if not a:
        abort(404)                     # unknown, or someone else's locked album
    if a.get("sealed"):
        abort(401, "unlock the Locked folder first")
    db().execute("DELETE FROM album_media WHERE album_id = ?", (aid,))
    n = db().execute("DELETE FROM albums WHERE id = ?", (aid,)).rowcount
    db().commit()
    if not n:
        abort(404)
    return jsonify({"ok": True})


@app.get("/api/user_albums/<int:aid>/media")
def user_album_media(aid: int):
    a = _album_row(aid)
    if not a:
        abort(404)
    if a.get("sealed"):
        abort(401, "unlock the Locked folder first")
    rows = db().execute(
        f"""SELECT {_ALBUM_ITEM_COLS}
            FROM album_media am
            JOIN media m ON m.id = am.media_id
            LEFT JOIN favorites f ON f.media_id = m.id
            WHERE am.album_id = ? AND m.trashed_at IS NULL AND {_album_member_clause(a.get("private_to"))}
            ORDER BY COALESCE(m.taken_at, m.mtime) DESC""", (aid,)).fetchall()
    return jsonify([dict(r) for r in rows])


@app.post("/api/user_albums/<int:aid>/items")
def add_album_items(aid: int):
    a = _album_row(aid)
    if not a:
        abort(404)
    if a.get("sealed"):
        abort(401, "unlock the Locked folder first")
    ids = _visible_ids(_batch_ids())
    now = time.time()
    before = db().execute("SELECT COUNT(*) FROM album_media WHERE album_id = ?", (aid,)).fetchone()[0]
    db().executemany(
        "INSERT OR IGNORE INTO album_media (album_id, media_id, added_at) VALUES (?, ?, ?)",
        [(aid, i, now) for i in ids])
    after = db().execute("SELECT COUNT(*) FROM album_media WHERE album_id = ?", (aid,)).fetchone()[0]
    _touch_album(aid)
    db().commit()
    return jsonify({"ok": True, "added": after - before, "album": _album_row(aid)})


@app.delete("/api/user_albums/<int:aid>/items")
def remove_album_items(aid: int):
    a = _album_row(aid)
    if not a:
        abort(404)
    if a.get("sealed"):
        abort(401, "unlock the Locked folder first")
    ids = _batch_ids()
    cur = db().executemany(
        "DELETE FROM album_media WHERE album_id = ? AND media_id = ?", [(aid, i) for i in ids])
    _touch_album(aid)
    db().commit()
    return jsonify({"ok": True, "removed": cur.rowcount, "album": _album_row(aid)})


@app.post("/api/user_albums/<int:aid>/share")
def share_user_album(aid: int):
    """Mint (or return) the public link token for an album: /s/a/<token>."""
    import secrets

    a = _album_row(aid)
    if not a:
        abort(404)
    if a.get("locked"):
        abort(403, "a locked album cannot be shared")
    token = a.get("share_token") or secrets.token_urlsafe(12)
    if not a.get("share_token"):
        db().execute("UPDATE albums SET share_token = ? WHERE id = ?", (token, aid))
        db().commit()
    return jsonify({"ok": True, "token": token, "url": f"/s/a/{token}"})


@app.delete("/api/user_albums/<int:aid>/share")
def revoke_album_share(aid: int):
    a = _album_row(aid)
    if not a:
        abort(404)
    db().execute("UPDATE albums SET share_token = NULL WHERE id = ?", (aid,))
    db().commit()
    return jsonify({"ok": True})


@app.get("/api/cameras")
def list_cameras():
    """Group library by the device that took each photo (EXIF make/model),
    so the UI can categorize by iPhone / Galaxy / Canon / etc."""
    # Single pass (window functions) instead of a per-camera correlated
    # subquery: 1.3 s -> ~70 ms on a 42k-row library.
    rows = db().execute(
        """WITH t AS (
             SELECT id, camera_make, camera_model,
                    ROW_NUMBER() OVER (
                        PARTITION BY COALESCE(camera_model, camera_make)
                        ORDER BY COALESCE(taken_at, mtime) DESC) AS rn,
                    COUNT(*) OVER (
                        PARTITION BY COALESCE(camera_model, camera_make)) AS count
             FROM media
             WHERE (camera_model IS NOT NULL OR camera_make IS NOT NULL)
               AND trashed_at IS NULL AND private_to IS NULL)
           SELECT camera_make AS make, camera_model AS model, count, id AS cover
           FROM t WHERE rn = 1 ORDER BY count DESC"""
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        # key is what the client passes back as ?camera=… ; label is friendly.
        d["key"] = d["model"] or d["make"]
        d["label"] = _camera_label(d["make"], d["model"])
        out.append(d)
    return jsonify(out)


# Map common EXIF make/model strings to a friendly device family name.
def _camera_label(make: str | None, model: str | None) -> str:
    make_l = (make or "").lower()
    model = model or ""
    model_l = model.lower()
    if "apple" in make_l or model_l.startswith("iphone") or model_l.startswith("ipad"):
        return model or "iPhone"
    if "samsung" in make_l:
        return f"Samsung Galaxy ({model})" if model else "Samsung Galaxy"
    if "google" in make_l or model_l.startswith("pixel"):
        return model or "Google Pixel"
    if make and model:
        # Avoid "Canon Canon EOS…" duplication.
        return model if model_l.startswith(make_l) else f"{make} {model}"
    return model or make or "Unknown device"


# ---------- Passport / ID photo ----------


def passport_crop_box(face_bbox, img_w: int, img_h: int,
                      head_frac: float = 0.58) -> tuple[int, int, int, int]:
    """Square crop around a face so the head is ~head_frac of the crop height
    (US passport spec wants 50-69%). Face centered horizontally; headroom of
    ~55% of head height above the box (hair). Clamped to image bounds."""
    x1, y1, x2, y2 = face_bbox
    head_h = y2 - y1
    side = head_h / head_frac
    cx = (x1 + x2) / 2
    top = y1 - 0.55 * head_h * (1 - head_frac) / 0.42  # headroom above bbox
    left = cx - side / 2
    # clamp, keeping the square inside the image
    side = min(side, img_w, img_h)
    left = max(0, min(left, img_w - side))
    top = max(0, min(top, img_h - side))
    return (int(left), int(top), int(left + side), int(top + side))


def _person_matte(im):
    """Alpha matte of the person via rembg (AI segmentation). Removes the
    background INCLUDING cast shadows, which color-threshold whitening can't.
    Returns a PIL 'L' image, or raises if rembg isn't installed."""
    from rembg import remove
    rgba = remove(im.convert("RGB"))
    return rgba.split()[-1]


@app.get("/api/media/<mid>/passport")
def media_passport(mid: str):
    """2x2-style ID photo: person segmented onto pure white, square crop with
    the head at ~58% height. ?size=600 controls output pixels."""
    r = db().execute("SELECT * FROM media WHERE id = ?", (mid,)).fetchone()
    if not r or r["kind"] != "photo":
        abort(404)
    src = _library_file(r["path"])
    if src is None:
        abort(404)
    try:
        face = db().execute(
            "SELECT bbox FROM faces WHERE media_id = ? "
            "ORDER BY (score) DESC LIMIT 1", (mid,)).fetchone()
    except sqlite3.OperationalError:
        face = None
    if not face:
        abort(404, "no face detected in this photo")
    size = _int_arg("size", 600, lo=200, hi=1200)
    with Image.open(src) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        try:
            matte = _person_matte(im)
        except Exception:
            abort(503, "background removal unavailable (pip install rembg)")
        white = Image.new("RGB", im.size, (255, 255, 255))
        white.paste(im, mask=matte)
        bbox = tuple(int(float(v)) for v in face["bbox"].split(","))
        crop = white.crop(passport_crop_box(bbox, im.width, im.height))
        crop = crop.resize((size, size), Image.LANCZOS)
        buf = io.BytesIO()
        crop.save(buf, "JPEG", quality=95)
        buf.seek(0)
        return send_file(buf, mimetype="image/jpeg")


_place_cache: dict = {}


def _place_for(lat: float, lng: float) -> str | None:
    """Offline reverse geocode to 'City, Region, CC' (reverse_geocoder pkg)."""
    key = (round(lat, 3), round(lng, 3))
    if key in _place_cache:
        return _place_cache[key]
    place = None
    try:
        import reverse_geocoder as rg
        hit = rg.search((lat, lng), mode=1)[0]
        place = ", ".join(
            x for x in (hit.get("name"), hit.get("admin1"), hit.get("cc")) if x)
    except Exception:
        pass
    _place_cache[key] = place
    return place


@app.get("/api/media/<mid>")
def media_meta(mid: str):
    r = db().execute("SELECT * FROM media WHERE id = ?", (mid,)).fetchone()
    if not r:
        abort(404)
    d = dict(r)
    # clip_indexer.py owns media.clip_embedding; the BLOB is not JSON
    # serializable and has no business in the client payload.
    d.pop("clip_embedding", None)
    d.pop("edited_hash", None)       # bookkeeping of ours; has_original is the answer
    # The people tagged in it, so a tag picker can show them checked.
    d["persons"] = [dict(p) for p in db().execute(
        """SELECT p.id, p.name FROM persons p JOIN person_media pm ON pm.person_id = p.id
           WHERE pm.media_id = ? ORDER BY p.name""", (mid,))]
    if d.get("lat") is not None and d.get("lng") is not None:
        d["place"] = _place_for(d["lat"], d["lng"])
    # Exposure settings (photos) / container facts (videos) are read from the
    # file on demand rather than indexed: cheap, and no rescan for old rows.
    p = Path(d.get("path") or "")
    if p.is_file():
        if d.get("kind") == "photo":
            d["exposure"] = _exposure_info(p)
            d["has_original"] = _live_backup(r) is not None
        elif d.get("kind") == "video":
            d["video"] = _video_info(p)
    return jsonify(d)


# Thumbnails only change when the photo is edited/rotated, which bumps
# edit_version; clients put that in ?v= so a versioned URL can be cached
# forever. An unversioned URL still gets a short max-age so a page reload
# is served from the browser/Coil cache instead of 80 round trips.
THUMB_MAX_AGE_VERSIONED = 365 * 24 * 3600
THUMB_MAX_AGE_PLAIN = 600


def _thumb_max_age() -> int:
    return THUMB_MAX_AGE_VERSIONED if request.args.get("v") else THUMB_MAX_AGE_PLAIN


@app.get("/api/media/<mid>/thumb")
def media_thumb(mid: str):
    # Only the columns ensure_thumb needs: SELECT * would drag the CLIP
    # embedding BLOB through for every tile.
    r = db().execute(
        "SELECT id, path, kind FROM media WHERE id = ?", (mid,)
    ).fetchone()
    if not r:
        abort(404)
    return _send_rendition(ensure_thumb(r, snap_thumb_size(request.args.get("w"))))


def _send_rendition(p: Path | None):
    if not p:
        # Unreadable/corrupt source — serve a neutral placeholder so the grid
        # shows a tile instead of a broken image + noisy 500.
        return send_file(
            io.BytesIO(_placeholder_thumb()), mimetype="image/jpeg",
            max_age=THUMB_MAX_AGE_PLAIN,
        )
    resp = send_file(p, mimetype="image/jpeg", conditional=True,
                     max_age=_thumb_max_age())
    if request.args.get("v"):
        resp.headers["Cache-Control"] += ", immutable"
    return resp


@app.get("/api/media/<mid>/preview")
def media_preview(mid: str):
    """Viewer-sized JPEG (max edge 2048), cached like a thumbnail: the same
    ?v=edit_version immutable scheme, invalidated by edit/rotate."""
    r = db().execute(
        "SELECT id, path, kind FROM media WHERE id = ?", (mid,)
    ).fetchone()
    if not r:
        abort(404)
    return _send_rendition(ensure_preview(r))


# Direct playback of the original is only offered when the link can carry it:
# above this the transcode (1080p, 4-6 Mbit/s) starts faster and never stalls.
DIRECT_PLAY_MAX_BITRATE = int(os.environ.get("DIRECT_PLAY_MAX_BITRATE", str(16_000_000)))
DIRECT_PLAY_MAX_HEIGHT = 1080


def _video_facts(r: sqlite3.Row) -> dict:
    """codec/bitrate/height for a video row, probing and storing them when the
    row predates these columns."""
    facts = {"codec": r["codec"], "bitrate": r["bitrate"], "height": r["height"], "width": r["width"]}
    if facts["codec"] is None or facts["height"] is None:
        m = _video_meta(Path(r["path"]))
        facts.update({k: m.get(k) for k in ("codec", "bitrate", "height", "width") if m.get(k) is not None})
        db().execute("UPDATE media SET codec = ?, bitrate = ?, width = ?, height = ? WHERE id = ?",
                     (facts["codec"], facts["bitrate"], facts["width"], facts["height"], r["id"]))
        db().commit()
    return facts


@app.get("/api/media/<mid>/play")
def media_play(mid: str):
    """Send the player to the original file or to the live transcode.
    ?codecs=h264,hevc lists what the client can decode (h264 assumed).
    Direct play needs a decodable codec, at most 1080p and a bitrate a Wi-Fi
    link can sustain; anything else (a 4K 55 Mbit/s drone clip) streams as
    1080p H.264 instead of buffering for 15 seconds."""
    r = db().execute("SELECT * FROM media WHERE id = ?", (mid,)).fetchone()
    if not r or r["kind"] != "video":
        abort(404)
    if _library_file(r["path"]) is None:
        abort(404)
    codecs = {c.strip().lower() for c in (request.args.get("codecs") or "h264").split(",") if c.strip()}
    codecs.add("h264")
    facts = _video_facts(r)
    codec = (facts["codec"] or "").lower()
    direct = (
        codec in codecs
        and (facts["height"] or 0) <= DIRECT_PLAY_MAX_HEIGHT
        and (facts["bitrate"] or 0) <= DIRECT_PLAY_MAX_BITRATE
        and (facts["bitrate"] or 0) > 0
        and r["ext"] in (".mp4", ".m4v", ".mov")
    )
    target = f"/api/media/{mid}/full" if direct else f"/api/media/{mid}/stream.mp4"
    resp = redirect(target, code=302)
    resp.headers["X-Chitra-Play"] = "direct" if direct else "transcode"
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/api/media/<mid>/stream.mp4")
def media_stream_mp4(mid: str):
    """Transcode any video to fragmented H.264 MP4 on the fly, hardware-accelerated
    via the detected GPU backend (NVENC / QSV / VideoToolbox / VAAPI), CPU otherwise.
    Lets Android play formats it doesn't natively support (e.g. some MKV/MOV codecs)."""
    r = db().execute("SELECT * FROM media WHERE id = ?", (mid,)).fetchone()
    if not r or r["kind"] != "video":
        abort(404)
    src = _library_file(r["path"])
    if src is None:
        abort(404)
    def cmd_for(backend: str) -> list[str]:
        in_args, out_args = gpu.transcode_args(backend)
        return [
            "ffmpeg", "-loglevel", "error",
            *in_args,
            "-i", str(src),
            # First video and (if any) first audio stream only. Camera and
            # drone files also carry timed-metadata/data tracks, which ffmpeg
            # would otherwise copy into the output as an "unknown" track;
            # browsers ignore it, ExoPlayer on Android refuses to play.
            "-map", "0:v:0", "-map", "0:a:0?", "-dn", "-sn",
            *out_args,
            "-c:a", "aac", "-b:a", "128k",
            # The muxer would otherwise add a timecode track from the
            # source's timecode tag: another data track ExoPlayer rejects.
            "-write_tmcd", "0",
            "-movflags", "frag_keyframe+empty_moov+faststart",
            "-f", "mp4", "pipe:1",
        ]

    # The GPU path first; if it produces nothing (a codec NVDEC cannot take,
    # a driver hiccup) the same request is served by the CPU encoder instead
    # of an empty response.
    backends = [VIDEO_BACKEND] + ([gpu.CPU] if VIDEO_BACKEND != gpu.CPU else [])

    def gen():
        import tempfile

        for backend in backends:
            err_file = tempfile.TemporaryFile()
            proc = subprocess.Popen(cmd_for(backend), stdout=subprocess.PIPE, stderr=err_file)
            streamed = False
            try:
                while True:
                    chunk = proc.stdout.read(1024 * 64)
                    if not chunk:
                        break
                    streamed = True
                    yield chunk
            finally:
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=5)
                except Exception:
                    pass
                try:
                    if proc.stdout:
                        proc.stdout.close()
                except Exception:
                    pass
            if streamed:
                err_file.close()
                return
            try:
                err_file.seek(0)
                err = (err_file.read() or b"").decode(errors="replace")
            except Exception:
                err = ""
            finally:
                err_file.close()
            app.logger.error("stream transcode (%s) produced no output for %s: %s",
                             backend, mid, err.strip()[-500:])

    return Response(gen(), mimetype="video/mp4")


@app.get("/api/media/<mid>/full")
def media_full(mid: str):
    r = db().execute("SELECT * FROM media WHERE id = ?", (mid,)).fetchone()
    if not r:
        abort(404)
    src = _library_file(r["path"])
    if src is None:
        abort(404)
    # Convert non-browser-native formats (HEIC, TIFF, BMP…) to JPEG on the fly
    if r["kind"] == "photo" and request.args.get("as") == "jpeg":
        return _send_as_jpeg(src)
    mime = r["mime"]
    if r["kind"] == "video":
        return serve_with_range(src, mime)
    return send_file(src, mimetype=mime, conditional=True, download_name=_download_name(src))


# ---------- Face clusters (populated by face_indexer.py) ----------


def cluster_thumb_path(cid: int, face_id: int) -> Path:
    """One file per face: the cover changes when its photo is locked."""
    d = CACHE_DIR / "clusters"
    d.mkdir(exist_ok=True)
    return d / f"{cid}-{face_id}.jpg"


@app.get("/api/clusters")
def list_clusters():
    try:
        # rep_media_id names the cover photo only when everyone may see it
        # (see _cluster_face): a locked item's id never leaves through here.
        rows = db().execute(
            """SELECT c.id, c.name, c.count, c.rep_face_id,
                      COALESCE(
                        (SELECT m.id FROM faces f JOIN media m ON m.id = f.media_id
                          WHERE f.id = c.rep_face_id AND m.private_to IS NULL AND m.trashed_at IS NULL),
                        (SELECT f.media_id FROM faces f JOIN media m ON m.id = f.media_id
                          WHERE f.cluster_id = c.id AND m.private_to IS NULL AND m.trashed_at IS NULL
                          ORDER BY f.score DESC LIMIT 1)) AS rep_media_id
               FROM clusters c
               ORDER BY (c.name IS NULL OR TRIM(c.name) = ''),
                        LOWER(c.name), c.count DESC"""
        ).fetchall()
    except sqlite3.OperationalError:
        # Face indexer hasn't run yet, so faces/clusters tables don't exist.
        return jsonify([])
    return jsonify([dict(r) for r in rows])


def _merge_clusters(src: int, dst: int) -> dict:
    """Move every face of cluster src into dst, recompute dst's count, cover
    face and centroid (so incremental assignment keeps working), and drop
    src. Same rule as face_indexer.merge_clusters; kept in sync by hand
    because that module imports the ML stack at import time."""
    import numpy as np

    conn = db()
    if src == dst or not conn.execute("SELECT 1 FROM clusters WHERE id = ?", (dst,)).fetchone():
        abort(400, "bad merge target")
    conn.execute("UPDATE faces SET cluster_id = ? WHERE cluster_id = ?", (dst, src))
    rows = conn.execute(
        "SELECT id, score, embedding FROM faces WHERE cluster_id = ?", (dst,)).fetchall()
    if rows:
        embs = np.stack([np.frombuffer(r["embedding"], dtype=np.float32) for r in rows])
        cent = embs.mean(axis=0)
        cent = cent / (np.linalg.norm(cent) or 1.0)
        rep = max(rows, key=lambda r: r["score"] or 0)["id"]
        conn.execute(
            "UPDATE clusters SET count = ?, rep_face_id = ?, centroid = ? WHERE id = ?",
            (len(rows), rep, cent.astype(np.float32).tobytes(), dst))
    conn.execute("DELETE FROM clusters WHERE id = ?", (src,))
    conn.commit()
    for cid in (src, dst):   # covers change: src is gone, dst may have a new rep face
        for p in (CACHE_DIR / "clusters").glob(f"{cid}-*.jpg"):
            p.unlink(missing_ok=True)
    r = conn.execute("SELECT id, name, count FROM clusters WHERE id = ?", (dst,)).fetchone()
    return dict(r)


def _require_face_tables(*tables: str) -> None:
    """Face groups exist only once face_indexer.py has run."""
    try:
        for t in tables:
            db().execute(f"SELECT 1 FROM {t} LIMIT 1")
    except sqlite3.OperationalError:
        abort(404, "no face groups yet: run face_indexer.py")


@app.post("/api/clusters/<int:cid>/merge")
def merge_cluster(cid: int):
    """Merge this face group into another (body: {"into": <cluster id>})."""
    _require_face_tables("clusters", "faces")
    into = _json_obj().get("into")
    try:
        if isinstance(into, bool):
            raise ValueError
        into = int(into)
    except (TypeError, ValueError):
        abort(400, "into required")
    if not db().execute("SELECT 1 FROM clusters WHERE id = ?", (cid,)).fetchone():
        abort(404)
    return jsonify({"ok": True, "merged_into": into, "cluster": _merge_clusters(cid, into)})


@app.post("/api/clusters/<int:cid>/name")
def name_cluster(cid: int):
    """Name a face group. The same name on two groups means the same person,
    so naming a group after an existing one merges it into that group - but
    only once the client confirms: without {"merge": true} the request is
    answered 409 with the existing group so the user can be asked first."""
    _require_face_tables("clusters")
    body = _json_obj()
    name = _str_field(body, "name").strip()
    if name:
        other = db().execute(
            "SELECT id, name, count FROM clusters WHERE id != ? AND name IS NOT NULL AND fold(name) = fold(?)",
            (cid, name)).fetchone()
        if other:
            if not body.get("merge"):
                return jsonify({"ok": False, "exists": True, "cluster": dict(other)}), 409
            merged = _merge_clusters(cid, other["id"])
            return jsonify({"ok": True, "merged_into": other["id"], "cluster": merged})
    db().execute("UPDATE clusters SET name = ? WHERE id = ?", (name or None, cid))
    db().commit()
    return jsonify({"ok": True})


@app.get("/api/clusters/<int:cid>/media")
def cluster_media(cid: int):
    try:
        rows = db().execute(
            f"""SELECT {_VIEWER_COLS}
               FROM media m LEFT JOIN favorites fav ON fav.media_id = m.id
               WHERE m.id IN (SELECT media_id FROM faces WHERE cluster_id = ?)
                 AND m.private_to IS NULL AND m.trashed_at IS NULL
               ORDER BY COALESCE(m.taken_at, m.mtime) DESC""",
            (cid,),
        ).fetchall()
    except sqlite3.OperationalError:
        return jsonify([])            # the face indexer has not run yet
    return jsonify([dict(r) for r in rows])


def _cluster_face(cid: int):
    """The face a group's cover shows: its representative face when that
    photo is visible to everyone, else the best-scoring face that is. A
    Locked or trashed photo never becomes anyone's cover."""
    try:
        return db().execute(
            """SELECT f.id AS face_id, f.bbox, m.path, (f.id = c.rep_face_id) AS is_rep
               FROM clusters c JOIN faces f ON f.cluster_id = c.id JOIN media m ON m.id = f.media_id
               WHERE c.id = ? AND m.private_to IS NULL AND m.trashed_at IS NULL
               ORDER BY is_rep DESC, f.score DESC LIMIT 1""",
            (cid,),
        ).fetchone()
    except sqlite3.OperationalError:
        return None


@app.get("/api/clusters/<int:cid>/thumb")
def cluster_thumb(cid: int):
    r = _cluster_face(cid)
    if not r:
        abort(404)
    p = cluster_thumb_path(cid, r["face_id"])
    if p.exists() and p.stat().st_size > 0:
        return send_file(p, mimetype="image/jpeg", conditional=True, max_age=60)
    src = _library_file(r["path"])
    if src is None:
        abort(404)
    try:
        x1, y1, x2, y2 = (int(v) for v in r["bbox"].split(","))
        with Image.open(src) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            w, h = im.size
            dx = int((x2 - x1) * 0.2)
            dy = int((y2 - y1) * 0.2)
            x1 = max(0, x1 - dx)
            y1 = max(0, y1 - dy)
            x2 = min(w, x2 + dx)
            y2 = min(h, y2 + dy)
            crop = im.crop((x1, y1, x2, y2))
            crop.thumbnail((256, 256), Image.LANCZOS)
            _atomic_save_image(crop, p, format="JPEG", quality=82)
        return send_file(p, mimetype="image/jpeg", conditional=True, max_age=60)
    except Exception as e:
        print(f"[cluster thumb] failed: {e}")
        abort(500)


@app.get("/api/faces/status")
def faces_status():
    cur = db()
    try:
        n_processed = cur.execute("SELECT COUNT(*) AS n FROM face_state").fetchone()["n"]
    except sqlite3.OperationalError:
        n_processed = 0
    try:
        n_faces = cur.execute("SELECT COUNT(*) AS n FROM faces").fetchone()["n"]
        n_clusters = cur.execute("SELECT COUNT(*) AS n FROM clusters").fetchone()["n"]
    except sqlite3.OperationalError:
        n_faces = n_clusters = 0
    n_total = cur.execute("SELECT COUNT(*) AS n FROM media WHERE kind='photo'").fetchone()["n"]
    return jsonify(
        {
            "processed": n_processed,
            "total_photos": n_total,
            "faces": n_faces,
            "clusters": n_clusters,
        }
    )


# ---------- Person tagging (manual stub; ready for ML later) ----------


@app.get("/api/persons")
def list_persons():
    rows = db().execute(
        """SELECT p.id, p.name, COUNT(pm.media_id) AS count
           FROM persons p LEFT JOIN person_media pm ON pm.person_id = p.id
           GROUP BY p.id, p.name ORDER BY p.name"""
    ).fetchall()
    return jsonify([dict(r) for r in rows])


@app.post("/api/persons")
def create_person():
    name = _str_field(_json_obj(), "name").strip()
    if not name:
        abort(400, "name required")
    try:
        db().execute("INSERT INTO persons (name) VALUES (?)", (name,))
        db().commit()
    except sqlite3.IntegrityError:
        pass
    r = db().execute("SELECT id, name FROM persons WHERE name = ?", (name,)).fetchone()
    return jsonify(dict(r))


@app.post("/api/persons/<int:pid>/tag/<mid>")
def tag_person(pid: int, mid: str):
    _visible_or_404(mid)
    db().execute(
        "INSERT OR IGNORE INTO person_media (person_id, media_id) VALUES (?, ?)",
        (pid, mid),
    )
    db().commit()
    return jsonify({"ok": True})


@app.delete("/api/persons/<int:pid>/tag/<mid>")
def untag_person(pid: int, mid: str):
    db().execute(
        "DELETE FROM person_media WHERE person_id = ? AND media_id = ?",
        (pid, mid),
    )
    db().commit()
    return jsonify({"ok": True})


@app.get("/api/persons/<int:pid>/media")
def media_of_person(pid: int):
    rows = db().execute(
        f"""SELECT {_VIEWER_COLS}
           FROM media m JOIN person_media pm ON pm.media_id = m.id
           LEFT JOIN favorites fav ON fav.media_id = m.id
           WHERE pm.person_id = ? AND m.private_to IS NULL AND m.trashed_at IS NULL
           ORDER BY COALESCE(m.taken_at, m.mtime) DESC""",
        (pid,),
    ).fetchall()
    return jsonify([dict(r) for r in rows])


# ---------- Simple web UI ----------


@app.get("/")
def index():
    return send_from_directory(APP_DIR / "static", "index.html")


@app.get("/static/<path:p>")
def static_file(p):
    return send_from_directory(APP_DIR / "static", p)


@app.get("/favicon.ico")
def favicon():
    return ("", 204)


# ---------- Entrypoint ----------


def _lower_priority() -> None:
    """Drop the calling thread's CPU priority (Linux nice is per-thread, and
    threads spawned afterwards inherit it). Background work must lose to
    request handling, never the other way round."""
    try:
        os.nice(10)
    except (OSError, AttributeError):
        pass


def start_thumb_warmer() -> None:
    """Pre-generate missing thumbnails in the background (THUMB_WARM=1) so
    grids don't pay the ffmpeg/decode cost on first view."""
    def loop():
        from concurrent.futures import ThreadPoolExecutor
        while _scan_state.get("running"):
            time.sleep(5)
        _lower_priority()
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        # Photos first: they cost ~100ms each vs seconds per video, so the
        # grid becomes browsable long before the slow tail of videos.
        rows = conn.execute(
            "SELECT * FROM media WHERE trashed_at IS NULL "
            "ORDER BY (kind != 'photo'), taken_at DESC"
        ).fetchall()
        conn.close()
        todo = [r for r in rows
                if not (p := thumb_path_for(r["id"])).exists() or p.stat().st_size == 0]
        made = 0
        with ThreadPoolExecutor(max_workers=4) as pool:
            for _ in pool.map(ensure_thumb, todo):
                made += 1
                if made % 500 == 0:
                    print(f"[thumbwarm] {made}/{len(todo)}")
        print(f"[thumbwarm] done, attempted {made} thumbnails")
    threading.Thread(target=loop, daemon=True, name="thumbwarm").start()


def start_hash_backfill() -> None:
    """Fill media.content_hash for rows indexed before hashing existed, in
    the background after the startup scan: one small read per file, so a
    42k-item library takes minutes, not hours. When the hash parameters
    changed since the rows were hashed, every row is redone; until then
    de-duplication falls back to name + size for rows still NULL."""
    def loop():
        while _scan_state.get("running"):
            time.sleep(5)
        _lower_priority()
        conn = sqlite3.connect(DB_PATH)
        stored = conn.execute("SELECT value FROM scan_state WHERE key = 'hash_scheme'").fetchone()
        if (stored[0] if stored else None) != HASH_SCHEME:
            print(f"[hash] scheme changed to {HASH_SCHEME}: recomputing every content hash")
            conn.execute("UPDATE media SET content_hash = NULL")
            conn.execute("UPDATE absent_media SET content_hash = NULL")
            conn.execute("INSERT OR REPLACE INTO scan_state (key, value) VALUES ('hash_scheme', ?)",
                         (HASH_SCHEME,))
            conn.commit()
        # Files that were missing the last time may be back.
        conn.execute("UPDATE media SET content_hash = NULL WHERE content_hash = '-'")
        conn.commit()
        done = 0
        while True:
            rows = conn.execute(
                "SELECT id, path FROM media WHERE content_hash IS NULL LIMIT 200").fetchall()
            if not rows:
                break
            updates = []
            for mid, path in rows:
                h = quick_hash_file(Path(path))
                # A missing file gets a sentinel so the loop cannot spin on it.
                updates.append((h or "-", mid))
            conn.executemany("UPDATE media SET content_hash = ? WHERE id = ?", updates)
            conn.commit()
            done += len(rows)
            if done % 2000 == 0:
                print(f"[hash] {done} rows hashed")
        conn.close()
        if done:
            print(f"[hash] backfill done, {done} rows")
    threading.Thread(target=loop, daemon=True, name="hashfill").start()


def start_clip_warmer() -> None:
    """Load the CLIP model + embedding matrix in the background after the
    startup scan, so the first /api/memories (which the phone app calls on
    every refresh) doesn't pay the multi-second model load."""
    def loop():
        while _scan_state.get("running"):
            time.sleep(2)
        t0 = time.time()
        with app.app_context():
            ok = _load_clip_index()
        print(f"[clipwarm] {'loaded' if ok else 'unavailable'} in {time.time() - t0:.1f}s")
    threading.Thread(target=loop, daemon=True, name="clipwarm").start()


def _serve(host: str, port: int) -> None:
    """Waitress when available: a fixed thread pool with HTTP keep-alive, so a
    grid of 80 thumbnails rides 6 connections instead of 80 TCP handshakes
    (werkzeug's dev server answers every request with Connection: close).
    CHITRA_SERVER=werkzeug forces the dev server."""
    want = os.environ.get("CHITRA_SERVER", "waitress").lower()
    if want != "werkzeug":
        try:
            from waitress import serve
        except ImportError:
            serve = None
        if serve is not None:
            threads = int(os.environ.get("THREADS", "16"))
            # waitress hands bodies to its single I/O thread in send_bytes
            # chunks (18 KB by default), and a 25 KB thumbnail then costs two
            # select() round trips: 80 tiles took 125 ms vs 65 ms on werkzeug.
            # A 1 MiB chunk sends any thumb in one go (50 ms for the same grid).
            send_bytes = int(os.environ.get("SEND_BYTES", str(1 << 20)))
            print(f"[server] waitress, {threads} threads, keep-alive on")
            serve(
                app, host=host, port=port, threads=threads,
                max_request_body_size=app.config["MAX_CONTENT_LENGTH"],
                channel_timeout=300, ident="chitra", send_bytes=send_bytes,
            )
            return
        print("[server] waitress not installed; falling back to werkzeug")
    app.run(host=host, port=port, threaded=True)


google_photos.install(sys.modules[__name__])


def main() -> None:
    init_db()
    google_photos.resume_exports()
    start_background_scan()
    start_purge_loop()
    if os.environ.get("THUMB_WARM", "0").lower() in ("1", "true", "yes"):
        start_thumb_warmer()
    start_hash_backfill()
    if os.environ.get("CLIP_WARM", "1").lower() in ("1", "true", "yes"):
        start_clip_warmer()
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", 8000))
    print(f"[server] listening on http://{host}:{port}")
    print(f"[server] media root: {MEDIA_ROOT}")
    print(f"[server] video backend: {gpu.describe(VIDEO_BACKEND)}")
    _serve(host, port)


if __name__ == "__main__":
    main()
