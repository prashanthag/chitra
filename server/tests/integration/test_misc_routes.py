"""Places, cameras, ID photos, health, static files and read-only mode."""
import io
import sys
import time
import types

import numpy as np
import pytest
from PIL import Image

import app as chitra
import face_indexer


@pytest.fixture
def places(library):
    library.photo("A/bangalore.jpg", gps=(12.9716, 77.5946))
    library.photo("A/mysore.jpg", gps=(12.2958, 76.6394))
    library.photo("A/near.jpg", gps=(12.9750, 77.5990))        # ~0.6 km from Bangalore
    library.photo("A/trashed.jpg", gps=(12.9716, 77.5946))
    library.photo("A/locked.jpg", gps=(12.9716, 77.5946))
    library.photo("A/nowhere.jpg")
    library.scan()
    library.set(library.id("trashed.jpg"), trashed_at=time.time())
    library.set(library.id("locked.jpg"), private_to=1)
    return library


@pytest.mark.req("REQ-MAP-001")
def test_locations_lists_visible_located_items(client, places):
    assert sorted(i["name"] for i in client.get("/api/locations").get_json()) == ["bangalore.jpg", "mysore.jpg", "near.jpg"]


@pytest.mark.req("REQ-MAP-002")
def test_media_near_radius_and_order(client, places):
    d = client.get("/api/media_near?lat=12.9716&lng=77.5946").get_json()
    assert [i["name"] for i in d["items"]] == ["bangalore.jpg", "near.jpg"] and d["total"] == 2
    assert d["items"][0]["distance_km"] == 0 and 0.4 < d["items"][1]["distance_km"] < 0.8
    d = client.get("/api/media_near?lat=12.9716&lng=77.5946&radius_km=200").get_json()
    assert [i["name"] for i in d["items"]][-1] == "mysore.jpg"


@pytest.mark.req("REQ-MAP-002", "REQ-HTTP-002")
@pytest.mark.parametrize("q", ["", "?lat=1", "?lng=1", "?lat=a&lng=1", "?lat=1&lng=1&radius_km=x", "?lat=nan&lng=nan"])
def test_media_near_bad_coordinates_are_client_errors(client, places, q):
    assert client.get(f"/api/media_near{q}").status_code == 400


@pytest.mark.req("REQ-CAM-001")
def test_cameras(client, library):
    library.photo("A/1.jpg", make="Apple", model="iPhone 13")
    library.photo("A/2.jpg", make="Apple", model="iPhone 13")
    library.photo("A/3.jpg", make="DJI")
    library.photo("A/4.jpg", make="Apple", model="iPhone 13")
    library.photo("A/none.jpg")
    library.scan()
    library.set(library.id("4.jpg"), trashed_at=time.time())
    out = client.get("/api/cameras").get_json()
    assert [(c["key"], c["label"], c["count"]) for c in out] == [("iPhone 13", "iPhone 13", 2), ("DJI", "DJI", 1)]
    assert {i["name"] for i in client.get("/api/media", query_string={"camera": out[0]["key"]}).get_json()["items"]} == {"1.jpg", "2.jpg"}


@pytest.fixture
def passport_photo(library):
    library.photo("A/face.jpg", size=(400, 500), color=(90, 120, 150))
    library.scan()
    mid = library.id("face.jpg")
    with library.connect() as c:
        face_indexer.ensure_schema(c)
    library.execute("INSERT INTO faces (media_id, bbox, score, embedding) VALUES (?, '150,150,250,280', 0.9, x'00')", (mid,))
    return mid


@pytest.mark.req("REQ-PASS-001")
def test_passport_with_stand_in_segmentation(client, passport_photo, monkeypatch):
    monkeypatch.setattr(chitra, "_person_matte", lambda im: Image.new("L", im.size, 255))
    r = client.get(f"/api/media/{passport_photo}/passport?size=300")
    im = Image.open(io.BytesIO(r.data))
    assert r.mimetype == "image/jpeg" and im.size == (300, 300)
    for size, want in (("50", 200), ("99999", 1200)):
        assert Image.open(io.BytesIO(client.get(f"/api/media/{passport_photo}/passport?size={size}").data)).size == (want, want)


@pytest.mark.req("REQ-PASS-001")
def test_passport_errors(client, library, passport_photo, monkeypatch):
    def no_rembg(im):
        raise ImportError("rembg")
    monkeypatch.setattr(chitra, "_person_matte", no_rembg)
    assert client.get(f"/api/media/{passport_photo}/passport").status_code == 503
    library.photo("A/noface.jpg")
    library.video("V/v.mp4")
    library.scan()
    assert client.get(f"/api/media/{library.id('noface.jpg')}/passport").status_code == 404
    assert client.get(f"/api/media/{library.id('v.mp4')}/passport").status_code == 404


@pytest.mark.req("REQ-HEALTH-001", "REQ-HTTP-001")
def test_health(client, library):
    library.photo("A/a.jpg")
    library.scan()
    h = client.get("/api/health").get_json()
    assert h["ok"] is True and h["items_indexed"] == 1 and h["clip_indexed"] == 0
    assert h["media_root_exists"] is True and h["heic_supported"] is True
    assert h["ui_version"] == int((chitra.APP_DIR / "static/index.html").stat().st_mtime)
    assert set(h["scan"]) == {"running", "scanned", "total_seen", "started_at"}
    library.execute("ALTER TABLE media ADD COLUMN clip_embedding BLOB")
    library.execute("UPDATE media SET clip_embedding = x'0000'")
    assert client.get("/api/health").get_json()["clip_indexed"] == 1


@pytest.mark.req("REQ-HTTP-001")
@pytest.mark.parametrize("path", ["/api/health", "/api/media", "/nope", "/api/media/0123456789abcdef"])
def test_server_timing_on_every_response(client, library, path):
    r = client.get(path)
    assert r.headers["Server-Timing"].startswith("app;dur=")


@pytest.mark.req("REQ-WEB-001")
def test_web_app_static_files_and_favicon(client, library):
    r = client.get("/")
    assert r.status_code == 200 and b"<title>" in r.data
    assert client.get("/static/manifest.json").status_code == 200
    assert client.get("/favicon.ico").status_code == 204
    assert client.get("/static/nope.js").status_code == 404


@pytest.mark.req("REQ-RO-001")
def test_read_only_mode(client, library, monkeypatch):
    library.photo("A/a.jpg")
    library.photo("A/b.jpg")
    library.scan()
    a, b = library.id("a.jpg"), library.id("b.jpg")
    monkeypatch.setattr(chitra, "READ_ONLY", True)
    blocked = [("post", f"/api/media/{a}/edit", {"brightness": 1.1}), ("post", f"/api/media/{a}/rotate?degrees=90", None),
               ("post", f"/api/media/{a}/archive", None), ("post", "/api/media/batch_delete", {"ids": [a]})]
    for method, path, body in blocked:
        r = getattr(client, method)(path, json=body)
        assert r.status_code == 403 and r.get_json() == {"ok": False, "error": "read-only library"}, path
    allowed = [("post", f"/api/media/{a}/favorite", None), ("post", f"/api/media/{a}/trash", None),
               ("post", f"/api/media/{a}/restore", None), ("post", "/api/media/batch_trash", {"ids": [b]}),
               ("post", "/api/media/batch_restore", {"ids": [b]}), ("post", f"/api/media/{a}/share", None),
               ("delete", f"/api/media/{a}/share", None), ("post", "/api/user_albums", {"name": "x"}),
               ("post", "/api/persons", {"name": "p"}), ("delete", "/api/persons/1/tag/x", None),
               ("post", "/api/rescan", None),
               ("post", "/api/upload/check", {"files": []}), ("get", "/api/media", None)]
    for method, path, body in allowed:
        assert getattr(client, method)(path, json=body).status_code == 200, path


# Pinned by mutation testing: each refusal names the parameter and the reason.
@pytest.mark.req("REQ-MAP-002", "REQ-HTTP-002")
@pytest.mark.parametrize("query, reason", [("lng=1", b"lat required"), ("lat=x&lng=1", b"lat must be a number"),
                                           ("lat=1&lng=inf", b"lng must be a finite number"),
                                           ("lat=nan&lng=1", b"lat must be a finite number")])
def test_near_explains_a_bad_coordinate(client, library, query, reason):
    r = client.get(f"/api/media_near?{query}")
    assert r.status_code == 400 and reason in r.data
