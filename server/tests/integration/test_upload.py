"""POST /api/upload and the pre-flight /api/upload/check."""
import io
import time

import pytest

import app as chitra
import support


def up(client, *files, **form):
    data = {**form, "file": [(io.BytesIO(b), n) for n, b in files]}
    r = client.post("/api/upload", data=data, content_type="multipart/form-data")
    assert r.status_code == 200, r.data[:300]
    return r.get_json()["items"]


@pytest.mark.req("REQ-UPLOAD-001", "REQ-UPLOAD-006")
def test_every_part_is_stored_and_indexed_at_once(client, library):
    items = up(client, ("a.jpg", support.jpeg_bytes(color=(1, 2, 3))), ("b.jpg", support.jpeg_bytes(color=(4, 5, 6))))
    assert [i["indexed"] for i in items] == [True, True]
    rows = library.rows("SELECT name, uploaded, added_at, album FROM media ORDER BY name")
    assert [(r["name"], r["uploaded"], r["album"]) for r in rows] == [("a.jpg", 1, "uploads"), ("b.jpg", 1, "uploads")]
    assert all(r["added_at"] > time.time() - 10 for r in rows)
    assert {i["name"] for i in client.get("/api/media?album=uploads&sort=added").get_json()["items"]} == {"a.jpg", "b.jpg"}


@pytest.mark.req("REQ-UPLOAD-002", "REQ-SEC-001")
@pytest.mark.parametrize("name", ["../../escape.jpg", "/etc/passwd.jpg", "..\\..\\win.jpg", "a/b/c/deep.jpg"])
def test_directory_components_are_discarded(client, library, name):
    items = up(client, (name, support.jpeg_bytes()))
    stored = library.rows("SELECT path FROM media")
    assert len(stored) == 1
    p = chitra.Path(stored[0]["path"]).resolve()
    assert library.media.resolve() in p.parents
    assert "/" not in items[0]["name"]


@pytest.mark.req("REQ-UPLOAD-003")
@pytest.mark.parametrize("name", ["notes.txt", "raw.dng", "noext", ".jpg", ""])
def test_unsupported_files_are_refused_and_not_written(client, library, name):
    items = up(client, (name, b"data"))
    assert items == [] if name == "" else items == [{"name": name, "indexed": False, "reason": "unsupported_ext"}]
    written = [p for p in library.media.rglob("*") if p.is_file()]
    assert written == []


@pytest.mark.req("REQ-UPLOAD-004", "REQ-HASH-002")
def test_duplicates_by_content_any_name(client, library):
    raw = support.jpeg_bytes(color=(9, 9, 9))
    first = up(client, ("IMG_1.jpg", raw))[0]
    again = up(client, ("renamed.jpg", raw))[0]
    assert again == {"id": first["id"], "name": "renamed.jpg", "indexed": True, "duplicate": True}
    assert len([p for p in library.media.rglob("*.jpg")]) == 1


@pytest.mark.req("REQ-UPLOAD-004", "REQ-HASH-002")
def test_trashed_copy_is_not_a_duplicate(client, library):
    raw = support.jpeg_bytes(color=(8, 8, 8))
    first = up(client, ("x.jpg", raw))[0]
    client.post(f"/api/media/{first['id']}/trash")
    again = up(client, ("x.jpg", raw))[0]
    assert not again.get("duplicate") and again["id"] != first["id"]


@pytest.mark.req("REQ-UPLOAD-005")
def test_exif_camera_files_by_capture_month(client, library):
    items = up(client, ("c.jpg", support.jpeg_bytes(make="Canon", model="Canon EOS R6", taken="2023:04:05 06:07:08")))
    r = library.row(items[0]["id"])
    assert r["path"].endswith("Canon EOS R6/2023/04-Apr/c.jpg") and r["album"] == "Canon EOS R6"


@pytest.mark.req("REQ-UPLOAD-005")
def test_exif_less_file_is_filed_under_the_uploading_phone(client, library):
    items = up(client, ("wa.jpg", support.jpeg_bytes()), device="Galaxy Z Fold6", device_make="samsung",
               folder="WhatsApp Images")
    r = library.row(items[0]["id"])
    assert "/samsung Galaxy Z Fold6/" in r["path"]
    assert (r["source_device"], r["source_folder"], r["uploaded"]) == ("Galaxy Z Fold6", "WhatsApp Images", 1)
    assert (r["camera_make"], r["camera_model"]) == ("samsung", "Galaxy Z Fold6")


@pytest.mark.req("REQ-UPLOAD-005")
def test_unknown_origin_lands_in_todays_uploads_folder(client, library):
    items = up(client, ("u.jpg", support.jpeg_bytes()))
    assert f"/uploads/{time.strftime('%Y-%m-%d')}/u.jpg" in library.row(items[0]["id"])["path"]


@pytest.mark.req("REQ-UPLOAD-005")
def test_name_clash_gets_a_suffix(client, library):
    a = up(client, ("same.jpg", support.jpeg_bytes(color=(1, 1, 1))))[0]
    b = up(client, ("same.jpg", support.jpeg_bytes(size=(70, 50), color=(2, 2, 2))))[0]
    assert (a["name"], b["name"]) == ("same.jpg", "same_1.jpg")
    assert library.row(b["id"])["path"].endswith("same_1.jpg")


@pytest.mark.req("REQ-UPLOAD-007")
def test_staging_is_hidden_and_left_empty(client, library):
    up(client, ("s.jpg", support.jpeg_bytes()))
    staging = library.media / "uploads/.incoming"
    assert staging.is_dir() and list(staging.iterdir()) == []
    library.scan()
    assert len(library.rows("SELECT id FROM media")) == 1


@pytest.mark.req("REQ-UPLOAD-007")
def test_body_over_the_limit_is_refused(client, library, monkeypatch):
    monkeypatch.setitem(chitra.app.config, "MAX_CONTENT_LENGTH", 1000)
    r = client.post("/api/upload", data={"file": (io.BytesIO(b"x" * 5000), "big.jpg")},
                    content_type="multipart/form-data")
    assert r.status_code == 413


@pytest.mark.req("REQ-UPLOAD-008")
def test_dot_named_upload_survives_a_rescan(client, library):
    items = up(client, (".hidden-looking.jpg", support.jpeg_bytes()))
    assert items[0]["indexed"]
    library.scan()
    assert len(library.rows("SELECT id FROM media")) == 1


@pytest.mark.req("REQ-UPLOAD-001")
def test_video_upload_records_stream_facts(client, library, tmp_path):
    v = support.video(tmp_path / "v.mp4", size="160x120")
    items = up(client, ("clip.mp4", v.read_bytes()))
    r = library.row(items[0]["id"])
    assert (r["kind"], r["codec"], r["width"], r["height"]) == ("video", "h264", 160, 120)


@pytest.mark.req("REQ-HASH-003")
def test_preflight_check(client, library):
    raw = support.jpeg_bytes(color=(3, 3, 3))
    first = up(client, ("IMG_5.jpg", raw))[0]
    size = len(raw)
    h = chitra.quick_hash(io.BytesIO(raw), size)
    r = client.post("/api/upload/check", json={"files": [
        {"name": "IMG_5.jpg", "size": size},
        {"name": "other-name.jpg", "size": size, "hash": h},
        {"name": "IMG_5.jpg", "size": size, "hash": "0" * 64},       # same name+size, different content
        {"name": "/DCIM/Camera/IMG_5.jpg", "size": size},
        {"name": "IMG_5.jpg"}, {"size": 5}, "junk", {"name": "IMG_5.jpg", "size": "big"},
    ]}).get_json()
    assert r["ids"] == [first["id"], first["id"], None, first["id"], None, None, None, None]
    assert r["exists"] == [True, True, False, True, False, False, False, False]


@pytest.mark.req("REQ-HASH-003")
@pytest.mark.parametrize("body, status", [({"files": []}, 200), ({}, 200), ({"files": "x"}, 400),
                                          ({"files": [{"name": "a", "size": 1}] * 501}, 400),
                                          ({"files": [{"name": "a", "size": 1}] * 500}, 200)])
def test_preflight_limits(client, library, body, status):
    assert client.post("/api/upload/check", json=body).status_code == status
