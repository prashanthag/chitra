"""Moving files between folder albums, and organising old uploads."""
import time

import pytest

import app as chitra
import support


def local(y, mo, d):
    return time.mktime((y, mo, d, 12, 0, 0, 0, 0, -1))


@pytest.mark.req("REQ-ORG-002")
def test_move_files_by_capture_date_and_keeps_ids(client, library):
    library.photo("Old/a.jpg")
    library.photo("Old/b.jpg")
    library.scan()
    a, b = library.id("a.jpg"), library.id("b.jpg")
    library.set(a, taken_at=local(2022, 3, 4))
    client.post(f"/api/media/{a}/favorite")
    r = client.post("/api/media/move", json={"ids": [a, b, "missing"], "album": "  Holidays  "}).get_json()
    assert (r["moved"], r["skipped"], r["album"]) == (2, 1, "Holidays")
    row = library.row(a)
    assert row["path"].endswith("Holidays/2022/03-Mar/a.jpg") and row["album"] == "Holidays"
    assert library.path("Holidays/2022/03-Mar/a.jpg").exists() and not library.path("Old/a.jpg").exists()
    assert [i["id"] for i in client.get("/api/media?favorites=1").get_json()["items"]] == [a]
    library.scan()                                           # the index agrees with the disk
    assert library.row(a)["album"] == "Holidays"


@pytest.mark.req("REQ-ORG-002")
@pytest.mark.parametrize("album", ["", "   ", "uploads", "UPLOADS", "_root", None, "/", "..."])
def test_move_refuses_bad_targets(client, library, album):
    library.photo("Old/a.jpg")
    library.scan()
    assert client.post("/api/media/move", json={"ids": [library.id("a.jpg")], "album": album}).status_code == 400


@pytest.mark.req("REQ-ORG-002")
def test_a_dot_prefixed_target_becomes_a_visible_folder(client, library):
    """Never a hidden folder the scanner would skip: the dot is stripped."""
    library.photo("Old/a.jpg")
    library.scan()
    r = client.post("/api/media/move", json={"ids": [library.id("a.jpg")], "album": ".hidden"}).get_json()
    assert r["album"] == "hidden" and r["moved"] == 1
    library.scan()
    assert library.row(library.id("a.jpg"))["album"] == "hidden"


@pytest.mark.req("REQ-ORG-002", "REQ-SEC-001")
def test_move_target_cannot_escape_the_library(client, library):
    library.photo("Old/a.jpg")
    library.scan()
    r = client.post("/api/media/move", json={"ids": [library.id("a.jpg")], "album": "../../etc"}).get_json()
    assert r["album"] == "etc"
    assert library.media.resolve() in chitra.Path(library.row(library.id("a.jpg"))["path"]).resolve().parents


@pytest.mark.req("REQ-ORG-002")
def test_moving_within_the_same_folder_is_a_skip(client, library):
    library.photo("Holidays/2022/03-Mar/a.jpg")
    library.scan()
    a = library.id("a.jpg")
    library.set(a, taken_at=local(2022, 3, 4))
    assert client.post("/api/media/move", json={"ids": [a], "album": "Holidays"}).get_json()["skipped"] == 1


@pytest.mark.req("REQ-ORG-001")
def test_organize_moves_uploads_with_a_camera_and_keeps_ids(client, library):
    support.jpeg(library.path("uploads/2025-01-01/cam.jpg"), make="Apple", model="iPhone 13", taken="2021:08:09 10:11:12")
    support.jpeg(library.path("uploads/2025-01-01/anon.jpg"))
    library.scan()
    cam, anon = library.id("cam.jpg"), library.id("anon.jpg")
    chitra.organize_uploads()
    assert library.row(cam)["path"].endswith("Apple iPhone 13/2021/08-Aug/cam.jpg")
    assert library.row(cam)["uploaded"] == 1
    assert library.row(anon)["path"].endswith("uploads/2025-01-01/anon.jpg")
    assert client.get("/api/uploads/organize").get_json() == {"running": False, "moved": 1, "skipped": 0, "total": 1}


@pytest.mark.req("REQ-ORG-001")
def test_organize_endpoint_starts_once(client, library, monkeypatch):
    started = []
    monkeypatch.setattr(chitra.threading, "Thread",
                        lambda target, **k: type("T", (), {"start": lambda self: started.append(target)})())
    assert client.post("/api/uploads/organize").get_json()["ok"] is True
    chitra._organize_state["running"] = True
    client.post("/api/uploads/organize")
    assert len(started) == 1


@pytest.mark.req("REQ-ORG-001")
def test_organize_skips_files_it_cannot_move(library, monkeypatch):
    support.jpeg(library.path("uploads/d/x.jpg"), make="Canon", model="Canon R")
    support.jpeg(library.path("uploads/d/gone.jpg"), make="Canon", model="Canon R")
    library.scan()
    library.path("uploads/d/gone.jpg").unlink()
    real = chitra.Path.rename
    monkeypatch.setattr(chitra.Path, "rename", lambda self, t: (_ for _ in ()).throw(OSError("EXDEV")))
    chitra.organize_uploads()
    monkeypatch.setattr(chitra.Path, "rename", real)
    assert chitra._organize_state["skipped"] == 2 and chitra._organize_state["moved"] == 0
    assert library.row(library.id("x.jpg"))["path"].endswith("uploads/d/x.jpg")
