"""The world misbehaving: unreadable files, full disks, slow tools, clients
that hang up."""
import errno
import io
import os
import subprocess
import time

import pytest

import app as chitra
import support


@pytest.mark.req("REQ-THUMB-004", "REQ-SCAN-012")
@pytest.mark.skipif(os.geteuid() == 0, reason="root reads everything")
def test_unreadable_file(client, library):
    p = library.photo("A/locked-down.jpg")
    library.scan()
    mid = library.id("locked-down.jpg")
    os.chmod(p, 0)
    try:
        assert client.get(f"/api/media/{mid}/thumb").data == chitra._placeholder_thumb()
        assert client.get(f"/api/media/{mid}").status_code == 200
        support.touch(p)
        library.scan()                              # a rescan copes too
        assert client.get(f"/api/media/{mid}/full").status_code in (403, 404, 500)
    finally:
        os.chmod(p, 0o644)


@pytest.mark.req("REQ-UPLOAD-007")
def test_a_failed_write_leaves_no_partial_file_or_row(client, library, monkeypatch):
    from werkzeug.datastructures import FileStorage

    def full_disk(self, dst, *a, **k):
        with open(dst, "wb") as fh:
            fh.write(b"half")
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(FileStorage, "save", full_disk)
    r = client.post("/api/upload", data={"file": (io.BytesIO(support.jpeg_bytes()), "x.jpg")},
                    content_type="multipart/form-data")
    assert r.status_code >= 500
    assert library.rows("SELECT id FROM media") == []
    assert [p for p in library.media.rglob("*") if p.is_file()] == []
    assert client.get("/api/health").status_code == 200


@pytest.mark.req("REQ-THUMB-004")
def test_unwritable_cache_still_serves_a_tile(client, library):
    library.photo("A/a.jpg")
    library.scan()
    os.chmod(chitra.THUMB_DIR, 0o500)
    try:
        r = client.get(f"/api/media/{library.id('a.jpg')}/thumb")
        assert r.status_code == 200 and r.mimetype == "image/jpeg"
    finally:
        os.chmod(chitra.THUMB_DIR, 0o755)


@pytest.mark.req("REQ-META-008", "REQ-SCAN-012")
def test_hanging_ffprobe_does_not_stall_indexing(library, monkeypatch):
    library.video("V/v.mp4")

    def timeout(*a, **k):
        raise subprocess.TimeoutExpired(a[0], 15)
    monkeypatch.setattr(chitra.subprocess, "run", timeout)
    library.scan()
    r = library.row(library.id("v.mp4"))
    assert r["kind"] == "video" and r["codec"] is None and r["taken_at"] is not None
    assert chitra._video_info(library.path("V/v.mp4")) == {}


@pytest.mark.req("REQ-VIDEO-002")
def test_client_hanging_up_mid_stream_stops_the_transcode(client, library):
    library.video("V/long.mp4", size="320x240", seconds=20, fps=25)
    library.scan()
    before = int(subprocess.run(["pgrep", "-c", "-f", "ffmpeg.*pipe:1"], capture_output=True, text=True).stdout or 0)
    r = client.get(f"/api/media/{library.id('long.mp4')}/stream.mp4", buffered=False)
    first = next(r.response)
    assert first
    r.close()
    time.sleep(0.5)
    after = int(subprocess.run(["pgrep", "-c", "-f", "ffmpeg.*pipe:1"], capture_output=True, text=True).stdout or 0)
    assert after <= before


@pytest.mark.req("REQ-ORG-002")
def test_move_into_an_unwritable_folder_is_skipped(client, library):
    library.photo("A/a.jpg")
    library.scan()
    target = library.media / "Frozen"
    target.mkdir()
    os.chmod(target, 0o500)
    try:
        r = client.post("/api/media/move", json={"ids": [library.id("a.jpg")], "album": "Frozen"}).get_json()
        assert (r["moved"], r["skipped"]) == (0, 1)
        assert library.path("A/a.jpg").exists()
    finally:
        os.chmod(target, 0o755)


@pytest.mark.req("REQ-LOCK-004", "REQ-AUTH-002")
def test_expired_or_deleted_sessions(accounts, library):
    tok = accounts.kit.token
    library.execute("DELETE FROM sessions WHERE token = ?", (tok,))
    assert accounts.kit.get("/api/media").status_code == 401
    assert accounts.kit.get("/api/auth/state").get_json()["user"] is None
