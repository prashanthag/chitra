"""Background jobs and CLI tools that share the index: migrations, warmers,
GPS backfill, thumbnail pre-warm, CLIP and face indexing, re-clustering,
and the server's startup wiring."""
import os
import sqlite3
import subprocess
import sys
import types

import numpy as np
import pytest
import torch

import app as chitra
import support

SERVER = chitra.APP_DIR


def run_inline(monkeypatch):
    """Make threading.Thread(target=f).start() run f right away."""
    monkeypatch.setattr(chitra.threading, "Thread",
                        lambda target, **k: types.SimpleNamespace(start=lambda: target()))
    monkeypatch.setattr(chitra, "_lower_priority", lambda: None)


@pytest.mark.req("REQ-SCAN-001")
def test_init_db_upgrades_an_old_schema_in_place(library):
    db = library.db_path
    db.unlink()
    c = sqlite3.connect(db)
    c.executescript("""
        CREATE TABLE media (id TEXT PRIMARY KEY, path TEXT UNIQUE NOT NULL, name TEXT NOT NULL, kind TEXT NOT NULL,
            ext TEXT NOT NULL, mime TEXT, size INTEGER, mtime REAL, taken_at REAL, width INTEGER, height INTEGER, album TEXT);
        INSERT INTO media (id, path, name, kind, ext, mtime, album) VALUES ('a', '/x/uploads/a.jpg', 'a.jpg', 'photo', '.jpg', 42.0, 'uploads');
        CREATE TABLE albums (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, cover_id TEXT, share_token TEXT,
            created_at REAL NOT NULL, updated_at REAL NOT NULL);
    """)
    c.commit()
    c.close()
    chitra.init_db()
    chitra.init_db()                                   # idempotent
    cols = {r["name"] for r in library.rows("PRAGMA table_info(media)")}
    assert {"trashed_at", "archived", "lat", "lng", "share_token", "edit_version", "camera_make", "camera_model",
            "added_at", "content_hash", "codec", "bitrate", "source_device", "source_folder", "uploaded",
            "private_to"} <= cols
    assert "private_to" in {r["name"] for r in library.rows("PRAGMA table_info(albums)")}
    row = library.rows("SELECT uploaded, added_at, edit_version, archived FROM media")[0]
    assert row == {"uploaded": 1, "added_at": 42.0, "edit_version": 0, "archived": 0}


@pytest.mark.req("REQ-HTTP-003")
def test_a_new_index_is_in_wal_mode_before_the_first_request(library, monkeypatch, tmp_path):
    support.point_app_at(chitra, library.media, tmp_path / "fresh", setattr_=monkeypatch.setattr)
    chitra.init_db()
    c = sqlite3.connect(chitra.DB_PATH)
    try:
        assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    finally:
        c.close()


@pytest.mark.req("REQ-SEARCH-001")
def test_init_db_adds_the_clip_index_once_the_column_exists(library):
    library.execute("ALTER TABLE media ADD COLUMN clip_embedding BLOB")
    chitra.init_db()
    assert library.rows("SELECT name FROM sqlite_master WHERE name = 'idx_media_clip'")


@pytest.mark.req("REQ-THUMB-003")
def test_thumb_warmer_makes_missing_thumbs_for_live_items(library, monkeypatch):
    library.photo("A/a.jpg")
    library.photo("A/t.jpg")
    library.video("V/v.mp4")
    library.scan()
    library.set(library.id("t.jpg"), trashed_at=1.0)
    monkeypatch.setattr(chitra, "_lower_priority", lambda: None)
    targets = []
    with monkeypatch.context() as m:     # the warmer's own pool needs the real Thread
        m.setattr(chitra.threading, "Thread", lambda target, **k: types.SimpleNamespace(start=lambda: targets.append(target)))
        chitra.start_thumb_warmer()
    targets[0]()
    made = sorted(p.name for p in chitra.THUMB_DIR.iterdir())
    assert made == sorted(f"{library.id(n)}.jpg" for n in ("a.jpg", "v.mp4"))


@pytest.mark.req("REQ-SEARCH-005")
def test_clip_warmer_loads_after_the_scan(library, monkeypatch):
    run_inline(monkeypatch)
    calls = []
    monkeypatch.setattr(chitra, "_load_clip_index", lambda: calls.append(1) or True)
    chitra.start_clip_warmer()
    assert calls == [1]


@pytest.mark.req("REQ-SCAN-001")
def test_main_wires_startup(library, monkeypatch):
    run_inline(monkeypatch)
    order = []
    monkeypatch.setattr(chitra, "scan_once", lambda: order.append("scan"))
    monkeypatch.setattr(chitra, "start_purge_loop", lambda: order.append("purge"))
    monkeypatch.setattr(chitra, "start_thumb_warmer", lambda: order.append("thumbs"))
    monkeypatch.setattr(chitra, "start_hash_backfill", lambda: order.append("hash"))
    monkeypatch.setattr(chitra, "start_clip_warmer", lambda: order.append("clip"))
    monkeypatch.setattr(chitra, "_serve", lambda host, port: order.append(("serve", host, port)))
    monkeypatch.setenv("THUMB_WARM", "1")
    monkeypatch.setenv("CLIP_WARM", "0")
    monkeypatch.setenv("HOST", "127.0.0.1")
    monkeypatch.setenv("PORT", "8123")
    chitra.main()
    assert order == ["scan", "purge", "thumbs", "hash", ("serve", "127.0.0.1", 8123)]


@pytest.mark.req("REQ-PERF-001")
def test_serve_prefers_waitress_with_keepalive_settings(monkeypatch):
    got = {}
    import waitress
    monkeypatch.setattr(waitress, "serve", lambda app, **kw: got.update(kw))
    monkeypatch.delenv("CHITRA_SERVER", raising=False)
    chitra._serve("0.0.0.0", 9)
    assert got["threads"] == 16 and got["send_bytes"] == 1 << 20 and got["port"] == 9
    monkeypatch.setenv("CHITRA_SERVER", "werkzeug")
    ran = []
    monkeypatch.setattr(chitra.app, "run", lambda **kw: ran.append(kw))
    chitra._serve("h", 1)
    assert ran == [{"host": "h", "port": 1, "threaded": True}]


@pytest.mark.req("REQ-META-007")
def test_gps_backfill_fills_coordinates(library, monkeypatch):
    import gps_backfill
    library.photo("A/g.jpg", gps=(48.8584, 2.2945))
    library.photo("A/n.jpg")
    library.scan()
    library.execute("UPDATE media SET lat = NULL, lng = NULL")
    monkeypatch.setattr(gps_backfill, "DB_PATH", library.db_path)
    gps_backfill.main()
    rows = {r["name"]: (r["lat"], r["lng"]) for r in library.rows("SELECT name, lat, lng FROM media")}
    assert rows["g.jpg"][0] == pytest.approx(48.8584, abs=1e-3) and rows["n.jpg"] == (None, None)
    monkeypatch.setattr(gps_backfill, "DB_PATH", library.root / "missing.db")
    with pytest.raises(SystemExit):
        gps_backfill.main()


def cli_env(library):
    return {**os.environ, "PHOTO_ROOT": str(library.media), "CACHE_DIR": str(library.cache),
            "GPU_BACKEND": "cpu", "LOG_REQUESTS": "0"}


@pytest.mark.req("REQ-THUMB-001")
def test_prewarm_script_generates_every_missing_thumb(library):
    library.photo("A/a.jpg")
    library.photo("A/b.jpg")
    library.scan()
    r = subprocess.run([sys.executable, str(SERVER / "prewarm_thumbs.py")], cwd=SERVER, env=cli_env(library),
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    assert "2 items, 2 missing thumbnails" in r.stdout
    assert len(list(chitra.THUMB_DIR.glob("*.jpg"))) == 2


@pytest.mark.req("REQ-THUMB-001")
def test_prewarm_script_refuses_a_missing_index(tmp_path):
    env = {**os.environ, "CACHE_DIR": str(tmp_path / "nocache"), "PHOTO_ROOT": str(tmp_path), "GPU_BACKEND": "cpu"}
    r = subprocess.run([sys.executable, str(SERVER / "prewarm_thumbs.py")], cwd=SERVER, env=env,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode != 0 and "index db not found" in r.stderr


@pytest.mark.req("REQ-FACE-006")
def test_recluster_script_rebuilds_groups_and_clears_covers(library):
    import face_indexer as fi
    rng = np.random.default_rng(7)
    a = rng.normal(size=512)
    a /= np.linalg.norm(a)
    with library.connect() as c:
        fi.ensure_schema(c)
        for i in range(4):
            v = a + rng.normal(size=512) * 0.005
            c.execute("INSERT INTO faces (media_id, bbox, score, embedding) VALUES (?, '0,0,100,100', 0.9, ?)",
                      (f"m{i}", (v / np.linalg.norm(v)).astype(np.float32).tobytes()))
    (library.cache / "clusters").mkdir()
    (library.cache / "clusters/1.jpg").write_bytes(b"old cover")
    r = subprocess.run([sys.executable, str(SERVER / "recluster.py")], cwd=SERVER, env=cli_env(library),
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr
    assert library.rows("SELECT count FROM clusters") == [{"count": 4}]
    assert not (library.cache / "clusters/1.jpg").exists()


class FakeClip(torch.nn.Module):
    def encode_image(self, x):
        return torch.ones(x.shape[0], 512) * torch.arange(1, x.shape[0] + 1)[:, None]


@pytest.mark.req("REQ-CLIP-001")
def test_clip_indexer_embeds_every_photo_and_marks_unreadable(library, monkeypatch):
    import clip_indexer
    library.photo("A/a.jpg")
    library.photo("A/b.jpg")
    library.video("V/v.mp4")
    support.corrupt(library.path("A/z_broken.jpg"))
    library.scan()
    monkeypatch.setattr(clip_indexer.open_clip, "create_model_and_transforms",
                        lambda *a, **k: (FakeClip(), None, lambda im: torch.zeros(3, 8, 8)))
    monkeypatch.setattr(clip_indexer.torch.cuda, "is_available", lambda: False)
    conn = sqlite3.connect(library.db_path)
    clip_indexer.ensure_schema(conn)
    clip_indexer.ensure_schema(conn)
    clip_indexer.index_all(conn)
    conn.close()
    rows = {r["name"]: r["clip_embedding"] for r in library.rows("SELECT name, clip_embedding FROM media")}
    assert rows["v.mp4"] is None
    for n in ("a.jpg", "b.jpg"):
        v = np.frombuffer(rows[n], np.float32)
        assert v.shape == (512,) and np.linalg.norm(v) == pytest.approx(1.0, abs=1e-5)
    assert rows["z_broken.jpg"] == b""                   # marked, so it is not retried every run


class FakeFace:
    def __init__(self, box, score, vec):
        self.bbox = np.array(box, dtype=np.float32)
        self.det_score = score
        self.normed_embedding = np.array(vec, dtype=np.float32)


class FakeAnalysis:
    instances = []

    def __init__(self, name=None, providers=None):
        self.name = name
        FakeAnalysis.instances.append(self)

    def prepare(self, ctx_id, det_size):
        self.ctx = ctx_id

    def get(self, img):
        # a face for wide images, none for tall ones
        return [FakeFace([1, 2, 30, 40], 0.93, [1.0] + [0.0] * 511)] if img.shape[1] > img.shape[0] else []


@pytest.mark.req("REQ-FACE-001")
def test_detect_stores_faces_and_marks_every_photo(library, monkeypatch):
    import face_indexer as fi
    library.photo("A/wide.jpg", size=(80, 40))
    library.photo("A/tall.jpg", size=(40, 80))
    library.photo("A/gone.jpg")
    library.scan()
    library.path("A/gone.jpg").unlink()
    conn = sqlite3.connect(library.db_path)
    fi.ensure_schema(conn)
    fi.detect(FakeAnalysis(), conn)
    faces = conn.execute("SELECT media_id, bbox, score FROM faces").fetchall()
    state = dict(conn.execute("SELECT media_id, n_faces FROM face_state").fetchall())
    conn.close()
    assert faces == [(library.id("wide.jpg"), "1,2,30,40", pytest.approx(0.93))]
    assert state == {library.id("wide.jpg"): 1, library.id("tall.jpg"): 0}       # the missing file waits


@pytest.mark.req("REQ-FACE-001", "REQ-FACE-005")
def test_face_indexer_main_resets_on_model_change_and_honours_limit(library, monkeypatch):
    import face_indexer as fi
    for i in range(3):
        library.photo(f"A/{i}.jpg", size=(80, 40))
    library.scan()
    conn = sqlite3.connect(library.db_path)
    fi.ensure_schema(conn)
    conn.execute("INSERT INTO faces (media_id, bbox, score, embedding) VALUES ('old', '0,0,1,1', 0.9, x'00')")
    conn.execute("INSERT INTO face_state (media_id, processed_at, n_faces) VALUES ('old', 1, 1)")
    conn.commit()
    conn.close()
    monkeypatch.setattr(fi, "DB_PATH", library.db_path)
    monkeypatch.setattr(fi, "FaceAnalysis", FakeAnalysis)
    monkeypatch.setattr(fi.gpu, "onnx_providers", lambda: (["CPUExecutionProvider"], -1))
    monkeypatch.setattr(fi, "_fix_nested_model_dir", lambda m: None)
    monkeypatch.setattr(fi.os, "nice", lambda n: 0)
    monkeypatch.setenv("FACE_MODEL", "antelopev2")
    monkeypatch.setenv("FACE_LIMIT", "2")
    monkeypatch.setenv("FACE_INCREMENTAL", "1")
    fi.main()
    rows = library.rows("SELECT media_id FROM faces")
    assert len(rows) == 2 and all(r["media_id"] != "old" for r in rows)       # old model's rows dropped
    assert library.rows("SELECT value FROM face_meta WHERE key = 'model'") == [{"value": "antelopev2"}]
    assert FakeAnalysis.instances[-1].name == "antelopev2" and FakeAnalysis.instances[-1].ctx == -1
