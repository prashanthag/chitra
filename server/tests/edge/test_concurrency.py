"""Requests that race each other, as double taps and parallel phones do."""
import io
import threading
import time

import pytest
from PIL import Image

import app as chitra
import support

# Real threads racing: meaningful at normal speed, but under mutmut's tracing
# every request is so slow that SQLite's 5 s busy wait runs out; the mutation
# runs leave them out (setup.cfg), the normal suite always runs them.
pytestmark = pytest.mark.timing


def parallel(n, fn):
    barrier = threading.Barrier(n)
    out = [None] * n

    def run(i):
        barrier.wait()
        out[i] = fn(i)
    threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    return out


@pytest.mark.req("REQ-FAV-001")
def test_double_tapped_favourite_never_errors(library):
    library.photo("A/a.jpg")
    library.scan()
    mid = library.id("a.jpg")
    def tap(i):
        r = chitra.app.test_client().post(f"/api/media/{mid}/favorite")
        return r.status_code, r.get_data(as_text=True)[-300:]
    answers = parallel(8, tap)
    assert [code for code, _ in answers] == [200] * 8, answers
    assert len(library.rows("SELECT * FROM favorites")) in (0, 1)


@pytest.mark.req("REQ-UPLOAD-004", "REQ-HASH-002")
def test_the_same_photo_uploaded_twice_at_once_is_stored_once(library, monkeypatch):
    raw = support.jpeg_bytes(color=(4, 4, 4))
    real = chitra._find_duplicate
    gate = threading.Barrier(2, timeout=5)

    calls = []

    def slow_check(*a, **k):                 # both requests check before either stores
        res = real(*a, **k)
        calls.append(1)
        if len(calls) <= 2:                  # the first check of each request
            try:
                gate.wait()
            except threading.BrokenBarrierError:
                pass
        return res
    monkeypatch.setattr(chitra, "_find_duplicate", slow_check)
    items = parallel(2, lambda i: chitra.app.test_client().post(
        "/api/upload", data={"file": (io.BytesIO(raw), "same.jpg")}, content_type="multipart/form-data").get_json())
    assert len([p for p in library.media.rglob("*.jpg")]) == 1
    assert len(library.rows("SELECT id FROM media")) == 1
    assert sorted(bool(r["items"][0].get("duplicate")) for r in items) == [False, True]


@pytest.mark.req("REQ-EDIT-003")
def test_double_tapped_rotate_turns_twice_and_never_corrupts(library):
    p = library.photo("A/r.jpg", size=(120, 60))
    library.scan()
    mid = library.id("r.jpg")
    codes = parallel(2, lambda i: chitra.app.test_client().post(f"/api/media/{mid}/rotate?degrees=90").status_code)
    assert codes == [200, 200]
    with Image.open(p) as im:
        im.load()
        assert im.size == (120, 60)                                   # 90 + 90 = 180
    row = library.row(mid)
    assert row["edit_version"] == 2 and (row["width"], row["height"]) == (120, 60)


@pytest.mark.req("REQ-SCAN-009", "REQ-UPLOAD-006")
def test_uploads_during_a_scan_are_kept(library):
    for i in range(30):
        library.photo(f"A/{i}.jpg")
    t = threading.Thread(target=chitra.scan_once)
    t.start()
    ids = [chitra.app.test_client().post(
        "/api/upload", data={"file": (io.BytesIO(support.jpeg_bytes(color=(40 * i, 200 - 30 * i, 90))), f"up{i}.jpg")},
        content_type="multipart/form-data").get_json()["items"][0]["id"] for i in range(5)]
    t.join(60)
    library.scan()
    rows = {r["id"]: r for r in library.rows("SELECT id, uploaded FROM media")}
    assert all(rows[i]["uploaded"] == 1 for i in ids) and len(rows) == 35


@pytest.mark.req("REQ-LOCK-004")
def test_parallel_logins_get_distinct_sessions(accounts):
    toks = parallel(6, lambda i: chitra.app.test_client().post(
        "/api/login", json={"name": "kit", "password": "kit-pass"}).get_json()["token"])
    assert len(set(toks)) == 6


@pytest.mark.req("REQ-HTTP-003")
def test_the_first_requests_to_a_new_index_never_collide(library, monkeypatch, tmp_path):
    """A first page load sends several requests at once, each on its own
    connection to an index nothing has used yet."""
    codes = []
    for n in range(40):
        support.point_app_at(chitra, library.media, tmp_path / f"fresh{n}", setattr_=monkeypatch.setattr)
        chitra.init_db()
        codes += parallel(4, lambda i: chitra.app.test_client().get("/api/media?limit=1").status_code)
    assert codes == [200] * len(codes)
