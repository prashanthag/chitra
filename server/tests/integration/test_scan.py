"""Scanning the library into the index (scan_once, /api/rescan)."""
import os
import threading
import time

import pytest

import app as chitra
import support


@pytest.mark.req("REQ-SCAN-003")
def test_hidden_files_folders_and_appledouble_are_skipped(library):
    library.photo("Trip/ok.jpg")
    library.photo("Trip/.hidden.jpg")
    library.photo(".thumbnails/t.jpg")
    library.photo("Trip/._ok.jpg")
    library.photo("uploads/.incoming/partial.jpg")
    library.scan()
    assert [r["name"] for r in library.rows("SELECT name FROM media")] == ["ok.jpg"]


@pytest.mark.req("REQ-SCAN-004")
def test_ids_are_stable_across_rescans_and_restarts(library):
    p = library.photo("Trip/a.jpg")
    library.scan()
    first = library.id("a.jpg")
    assert first == chitra.make_id(p)
    chitra.init_db()                                  # a restart runs init_db again
    library.scan()
    assert library.id("a.jpg") == first


@pytest.mark.req("REQ-SCAN-006")
def test_unchanged_files_are_not_read_again(library, monkeypatch):
    library.photo("A/a.jpg")
    library.photo("A/b.jpg")
    library.scan()
    calls = []
    real = chitra.extract_exif
    monkeypatch.setattr(chitra, "extract_exif", lambda *a, **k: calls.append(a[0]) or real(*a, **k))
    library.scan()
    assert calls == []
    support.touch(library.path("A/b.jpg"))
    library.scan()
    assert [p.name for p in calls] == ["b.jpg"]


@pytest.mark.req("REQ-SCAN-007")
def test_changed_file_is_reread(library):
    p = library.photo("A/a.jpg", size=(40, 30), taken="2020:01:01 00:00:00")
    library.scan()
    support.jpeg(p, size=(80, 60), taken="2021:02:02 00:00:00", make="Canon", model="Canon R6")
    support.touch(p)
    library.scan()
    r = library.row(library.id("a.jpg"))
    assert (r["width"], r["height"], r["camera_model"]) == (80, 60, "Canon R6")
    assert r["taken_at"] == chitra.parse_exif_datetime("2021:02:02 00:00:00")
    assert r["content_hash"] == chitra.quick_hash_file(p)


@pytest.mark.req("REQ-SCAN-007", "REQ-LOCK-008")
def test_changed_file_keeps_everything_the_user_did(library):
    """An external edit or sync tool touching a file must not undo the
    user's trash, archive, Locked folder, share link or edit version."""
    p = library.photo("A/a.jpg")
    library.scan()
    mid = library.id("a.jpg")
    library.set(mid, trashed_at=123.0, archived=1, private_to=1, share_token="tok", edit_version=4,
                uploaded=1, source_device="Pixel", source_folder="Camera", added_at=55.0)
    library.execute("INSERT INTO favorites (media_id, created_at) VALUES (?, 1)", (mid,))
    support.touch(p)
    library.scan()
    r = library.row(mid)
    assert {k: r[k] for k in ("trashed_at", "archived", "private_to", "share_token", "edit_version",
                               "uploaded", "source_device", "source_folder", "added_at")} == {
        # edit_version goes up: the content changed, cached renditions must go
        "trashed_at": 123.0, "archived": 1, "private_to": 1, "share_token": "tok", "edit_version": 5,
        "uploaded": 1, "source_device": "Pixel", "source_folder": "Camera", "added_at": 55.0}
    assert library.rows("SELECT media_id FROM favorites") == [{"media_id": mid}]


@pytest.mark.req("REQ-SCAN-008")
def test_deleted_files_leave_the_index_and_albums(library, client):
    library.photo("A/a.jpg")
    library.photo("A/b.jpg")
    library.scan()
    a, b = library.id("a.jpg"), library.id("b.jpg")
    alb = client.post("/api/user_albums", json={"name": "x", "media_ids": [a, b]}).get_json()["album"]["id"]
    os.remove(library.path("A/a.jpg"))
    library.scan()
    assert [r["name"] for r in library.rows("SELECT name FROM media")] == ["b.jpg"]
    assert [r["media_id"] for r in library.rows("SELECT media_id FROM album_media WHERE album_id = ?", (alb,))] == [b]


@pytest.mark.req("REQ-SCAN-009")
def test_only_one_scan_at_a_time(library, monkeypatch):
    for i in range(3):
        library.photo(f"A/{i}.jpg")
    started, release = threading.Event(), threading.Event()
    real = chitra.extract_exif

    def slow(*a, **k):
        started.set()
        release.wait(10)
        return real(*a, **k)
    monkeypatch.setattr(chitra, "extract_exif", slow)
    t = threading.Thread(target=chitra.scan_once)
    t.start()
    assert started.wait(10)
    assert chitra._scan_state["running"] is True
    chitra.scan_once()                                 # returns at once: one is running
    assert chitra._scan_state["running"] is True
    release.set()
    t.join(10)
    assert chitra._scan_state["running"] is False
    assert len(library.rows("SELECT id FROM media")) == 3


@pytest.mark.req("REQ-SCAN-010")
def test_missing_media_root_leaves_the_index_alone(library, monkeypatch, tmp_path):
    library.photo("A/a.jpg")
    library.scan()
    monkeypatch.setattr(chitra, "MEDIA_ROOT", tmp_path / "unplugged-drive")
    chitra.scan_once()
    assert len(library.rows("SELECT id FROM media")) == 1
    assert chitra._scan_state["running"] is False


@pytest.mark.req("REQ-SCAN-011", "REQ-SCAN-001")
def test_rescan_endpoint_reports_progress(library, client):
    for i in range(4):
        library.photo(f"A/{i}.jpg")
    r = client.post("/api/rescan")
    assert r.status_code == 200 and r.get_json()["ok"] is True
    # The scan thread may not have started yet: wait for its result, not
    # merely for "not running".
    deadline = time.time() + 20
    while time.time() < deadline:
        h = client.get("/api/health").get_json()
        if not h["scan"]["running"] and h["items_indexed"] == 4:
            break
        time.sleep(0.05)
    assert h["items_indexed"] == 4
    assert h["scan"]["scanned"] == 4 and h["scan"]["total_seen"] == 4 and h["scan"]["started_at"] > 0


@pytest.mark.req("REQ-SCAN-012")
def test_corrupt_media_is_indexed_without_failing_the_scan(library):
    support.corrupt(library.path("A/broken.jpg"))
    support.corrupt(library.path("A/broken.mp4"))
    support.corrupt(library.path("A/empty.png"), b"")
    library.photo("A/good.jpg")
    library.scan()
    rows = {r["name"]: r for r in library.rows("SELECT name, width, height, taken_at FROM media")}
    assert set(rows) == {"broken.jpg", "broken.mp4", "empty.png", "good.jpg"}
    assert rows["broken.jpg"]["width"] is None and rows["broken.jpg"]["taken_at"] is not None


@pytest.mark.req("REQ-SCAN-013")
def test_file_vanishing_mid_scan_is_skipped(library, monkeypatch):
    library.photo("A/a.jpg")
    gone = library.photo("A/gone.jpg")
    real_walk = os.walk

    def walk(root, *a, **k):
        for r, d, f in real_walk(root, *a, **k):
            if gone.exists():
                gone.unlink()                          # disappears after listing
            yield r, d, f
    monkeypatch.setattr(chitra.os, "walk", walk)
    library.scan()
    assert [r["name"] for r in library.rows("SELECT name FROM media")] == ["a.jpg"]


@pytest.mark.req("REQ-SCAN-005", "REQ-SCAN-002")
def test_nested_folders_use_the_top_level_album_and_extensions_any_case(library):
    library.photo("Canon/2019/03-Mar/IMG_1.JPG")
    support.png(library.path("Screens/s.PNG"))
    library.scan()
    assert {r["name"]: r["album"] for r in library.rows("SELECT name, album FROM media")} == {
        "IMG_1.JPG": "Canon", "s.PNG": "Screens"}
    assert {r["ext"] for r in library.rows("SELECT ext FROM media")} == {".jpg", ".png"}


@pytest.mark.req("REQ-HASH-004")
def test_hash_backfill_fills_missing_and_marks_missing_files(library, monkeypatch):
    library.photo("A/a.jpg")
    library.photo("A/b.jpg")
    library.scan()
    library.execute("UPDATE media SET content_hash = NULL")
    os.remove(library.path("A/b.jpg"))
    library.execute("INSERT OR REPLACE INTO scan_state (key, value) VALUES ('hash_scheme', ?)", (chitra.HASH_SCHEME,))

    started = []
    monkeypatch.setattr(chitra.threading, "Thread",
                        lambda target, **k: type("T", (), {"start": lambda self: (started.append(1), target())})())
    monkeypatch.setattr(chitra, "_lower_priority", lambda: None)
    chitra.start_hash_backfill()
    hashes = {r["name"]: r["content_hash"] for r in library.rows("SELECT name, content_hash FROM media")}
    assert hashes["a.jpg"] == chitra.quick_hash_file(library.path("A/a.jpg"))
    assert hashes["b.jpg"] == "-"


@pytest.mark.req("REQ-HASH-004")
def test_hash_scheme_change_recomputes_every_hash(library, monkeypatch):
    library.photo("A/a.jpg")
    library.scan()
    library.execute("UPDATE media SET content_hash = 'stale'")
    library.execute("INSERT OR REPLACE INTO scan_state (key, value) VALUES ('hash_scheme', 'v1:old')")
    monkeypatch.setattr(chitra.threading, "Thread",
                        lambda target, **k: type("T", (), {"start": lambda self: target()})())
    monkeypatch.setattr(chitra, "_lower_priority", lambda: None)
    chitra.start_hash_backfill()
    assert library.rows("SELECT content_hash FROM media")[0]["content_hash"] == chitra.quick_hash_file(library.path("A/a.jpg"))
    assert library.rows("SELECT value FROM scan_state WHERE key='hash_scheme'")[0]["value"] == chitra.HASH_SCHEME


def _pixel(client, mid, route="thumb"):
    from PIL import Image
    import io
    im = Image.open(io.BytesIO(client.get(f"/api/media/{mid}/{route}").data)).convert("RGB")
    return im.getpixel((im.width // 2 + 3, im.height // 2 + 3))


@pytest.mark.req("REQ-SCAN-007", "REQ-THUMB-007")
def test_a_changed_file_gets_fresh_renditions_and_a_new_version(client, library):
    p = library.photo("A/a.jpg", size=(64, 64), color=(220, 20, 20))
    library.scan()
    mid = library.id("a.jpg")
    assert _pixel(client, mid)[0] > 180 and _pixel(client, mid, "preview")[0] > 180     # red, now cached
    before = library.row(mid)["edit_version"]
    support.jpeg(p, size=(64, 64), color=(20, 200, 20))                                   # edited elsewhere
    support.touch(p)
    library.scan()
    assert _pixel(client, mid)[1] > 150 and _pixel(client, mid, "preview")[1] > 150     # green
    assert library.row(mid)["edit_version"] == before + 1                                 # clients refetch


@pytest.mark.req("REQ-SCAN-007", "REQ-SCAN-008", "REQ-THUMB-007")
def test_a_new_file_at_a_deleted_path_never_shows_the_old_picture(client, library):
    p = library.photo("A/IMG_0001.jpg", size=(64, 64), color=(220, 20, 20))
    library.scan()
    mid = library.id("IMG_0001.jpg")
    client.post(f"/api/media/{mid}/rotate?degrees=90")
    _pixel(client, mid)
    old_version = library.row(mid)["edit_version"]
    p.unlink()
    library.scan()                                                                         # pruned
    support.jpeg(p, size=(64, 64), color=(20, 20, 220))                                    # same path, new photo
    library.scan()
    assert library.id("IMG_0001.jpg") == mid
    assert _pixel(client, mid)[2] > 180                                                    # blue, not the old red
    assert library.row(mid)["edit_version"] > old_version                                  # a URL no client has cached


@pytest.mark.req("REQ-TRASH-002", "REQ-THUMB-007")
def test_an_upload_taking_a_deleted_items_place_gets_a_new_version(client, library):
    import io
    first = client.post("/api/upload", data={"file": (io.BytesIO(support.jpeg_bytes(color=(200, 0, 0))), "x.jpg")},
                        content_type="multipart/form-data").get_json()["items"][0]
    client.post(f"/api/media/{first['id']}/rotate?degrees=90")
    old_version = library.row(first["id"])["edit_version"]
    client.post(f"/api/media/{first['id']}/trash")
    client.post("/api/media/batch_delete", json={"ids": [first["id"]]})
    again = client.post("/api/upload", data={"file": (io.BytesIO(support.jpeg_bytes(color=(0, 0, 200))), "x.jpg")},
                        content_type="multipart/form-data").get_json()["items"][0]
    assert again["id"] == first["id"]                                                      # same path, same id
    assert library.row(again["id"])["edit_version"] > old_version
