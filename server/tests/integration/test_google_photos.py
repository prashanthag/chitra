"""Google Photos: connecting, sending, picking and Takeout imports."""
import io
import json
import os
import stat
import tarfile
import time
import urllib.parse
import zipfile

import pytest

import app as chitra
import fake_google
import google_photos as gp
import support

CLIENT = {"client_id": "123-abc.apps.googleusercontent.com", "client_secret": "shh-secret"}
ORIGIN = "https://photos.example.org"


@pytest.fixture
def google(monkeypatch):
    f = fake_google.FakeGoogle()
    for name, path in (("TOKEN_URL", "/token"), ("REVOKE_URL", "/revoke"), ("LIBRARY_URL", "/v1"), ("PICKER_URL", "/v1")):
        monkeypatch.setattr(gp, name, f.url + path)
    monkeypatch.setattr(gp, "RETRY_429", (0.01, 0.01))
    monkeypatch.setattr(gp, "RETRY_5XX", (0.01, 0.01, 0.01))
    monkeypatch.setattr(gp, "SPARE_DISK", 0)
    for k in ("_exports", "_picks", "_access", "_flows"):
        monkeypatch.setattr(gp, k, {})
    monkeypatch.setattr(gp, "_takeout", None)
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)
    yield f
    for job in [*gp._exports.values(), *gp._picks.values(), gp._takeout]:
        if job:
            job.cancel()
            job.thread and job.thread.join(10)
    f.close()


def begin(c, origin=ORIGIN):
    r = c.post("/api/google/connect", json={"origin": origin})
    assert r.status_code == 200, r.data
    return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(r.get_json()["url"]).query))


def connect(c, admin=None):
    assert (admin or c).post("/api/google/client", json=CLIENT).status_code == 200
    q = begin(c)
    r = c.get("/api/google/callback", query_string={"state": q["state"], "code": "good-code"})
    assert r.headers["Location"].endswith("/?google=connected"), r.headers["Location"]


def wait(job, state=None):
    for _ in range(1000):
        if (job.info["state"] == state) if state else not job.active:
            return job.info
        time.sleep(0.01)
    raise AssertionError(f"still {job.info}")


def add(library, *names, **kw):
    for i, n in enumerate(names):
        library.photo(n, color=(10 + i * 7, 20, 30), taken=f"2020:01:0{i % 9 + 1} 10:00:00", **kw)
    library.scan()
    return [library.id(os.path.basename(n)) for n in names]


# ---------- connecting ----------

@pytest.mark.req("REQ-GOOGLE-001", "REQ-GOOGLE-002")
def test_connecting_asks_only_for_what_is_needed_and_keeps_the_keys_private(client, google, library):
    client.post("/api/google/client", json=CLIENT)
    q = begin(client)
    assert q["redirect_uri"] == ORIGIN + "/api/google/callback"
    assert q["scope"].split() == list(fake_google.ALL_SCOPES)
    assert (q["access_type"], q["code_challenge_method"], q["response_type"]) == ("offline", "S256", "code")
    client.get("/api/google/callback", query_string={"state": q["state"], "code": "good-code"})
    import base64
    import hashlib
    sent = google.token_calls[0]["code_verifier"]
    assert base64.urlsafe_b64encode(hashlib.sha256(sent.encode()).digest()).rstrip(b"=").decode() == q["code_challenge"]
    s = client.get("/api/google/status")
    assert s.get_json()["connected"] and s.get_json()["can_send"] and s.get_json()["can_pick"]
    for secret in (b"RT", b"shh-secret"):
        assert secret not in s.data
    store = library.cache / "google_photos.json"
    assert stat.S_IMODE(store.stat().st_mode) == 0o600
    assert b"RT" not in library.db_path.read_bytes()


@pytest.mark.req("REQ-GOOGLE-002")
def test_a_callback_works_once_and_only_for_whoever_started(accounts, google):
    accounts.ana.post("/api/google/client", json=CLIENT)
    q = begin(accounts.kit)
    args = {"state": q["state"], "code": "good-code"}
    assert accounts.ana.get("/api/google/callback", query_string=args).headers["Location"].endswith("=expired")
    assert accounts.kit.get("/api/google/callback", query_string=args).headers["Location"].endswith("=expired")
    assert not accounts.ana.get("/api/google/status").get_json()["connected"]
    assert google.token_calls == []


@pytest.mark.req("REQ-GOOGLE-001")
@pytest.mark.parametrize("origin", ["http://192.168.68.10:8001", "https://192.168.68.10", "http://photos.example.org",
                                    "https://a.org/path", "javascript:alert(1)", "", "https://u@a.org"])
def test_addresses_google_refuses_are_explained_first(client, google, origin):
    client.post("/api/google/client", json=CLIENT)
    r = client.post("/api/google/connect", json={"origin": origin})
    assert r.status_code == 409 and "https" in r.get_json()["error"]


@pytest.mark.req("REQ-GOOGLE-001")
def test_missing_permission_denied_and_bad_code(client, google):
    client.post("/api/google/client", json=CLIENT)
    for args, word in (({"error": "access_denied"}, "denied"), ({"code": "bad"}, "failed")):
        q = begin(client)
        r = client.get("/api/google/callback", query_string={"state": q["state"], **args})
        assert r.headers["Location"].endswith("=" + word)
    google.scopes = fake_google.ALL_SCOPES[2]
    connect(client)
    r = client.post("/api/google/export", json={"ids": []})
    assert r.status_code == 409 and "permission" in r.get_json()["error"]


@pytest.mark.req("REQ-GOOGLE-002")
def test_disconnect_revokes_and_forgets(client, google, library):
    connect(client)
    assert client.post("/api/google/disconnect").status_code == 200
    assert google.revoked == ["RT"]
    assert "RT" not in (library.cache / "google_photos.json").read_text()
    assert not client.get("/api/google/status").get_json()["connected"]


@pytest.mark.req("REQ-GOOGLE-003")
def test_accounts_have_their_own_connection_and_members_no_admin_parts(accounts, google):
    connect(accounts.kit, admin=accounts.ana)
    assert accounts.kit.get("/api/google/status").get_json()["connected"]
    assert not accounts.ana.get("/api/google/status").get_json()["connected"]
    assert "takeout" not in accounts.kit.get("/api/google/status").get_json()
    for path in ("client", "takeout/import", "takeout/cancel", "takeout/clear", "takeout/files/a.zip"):
        assert accounts.kit.post("/api/google/" + path, json=CLIENT).status_code == 403, path
    kit = [u for u in accounts.ana.get("/api/users").get_json() if u["name"] == "kit"][0]["id"]
    assert accounts.ana.delete(f"/api/users/{kit}").status_code == 200
    assert google.revoked == ["RT"] and gp._account(kit) is None


# ---------- sending ----------

@pytest.mark.req("REQ-GOOGLE-004", "REQ-GOOGLE-005")
def test_sends_original_bytes_once(client, google, library):
    ids = add(library, "A/a.jpg", "A/b.jpg")
    connect(client)
    dry = client.post("/api/google/export", json={"ids": ids, "dry_run": True}).get_json()
    assert (dry["queued"], dry["bytes"]) == (2, sum(library.row(i)["size"] for i in ids))
    assert library.rows("SELECT * FROM google_exports") == [] and google.items == []
    client.post("/api/google/export", json={"ids": ids})
    assert wait(gp._exports[0])["state"] == "done"
    assert {i["name"]: i["bytes"] for i in google.items} == \
        {n: library.path("A/" + n).read_bytes() for n in ("a.jpg", "b.jpg")}
    again = client.post("/api/google/export", json={"ids": ids}).get_json()
    assert (again["queued"], again["already_sent"]) == (0, 2)
    assert client.get("/api/google/status").get_json()["export"]["done"] == 2
    # An edited photo is a new picture for Google.
    client.post(f"/api/media/{ids[0]}/rotate", json={"degrees": 90})
    assert client.post("/api/google/export", json={"ids": ids}).get_json()["queued"] == 1


@pytest.mark.req("REQ-GOOGLE-004")
def test_more_than_fifty_go_in_batches(client, google, library):
    ids = add(library, *[f"A/p{i}.jpg" for i in range(53)])
    connect(client)
    client.post("/api/google/export", json={"ids": ids})
    assert wait(gp._exports[0])["state"] == "done"
    assert len({i["name"] for i in google.items}) == len(google.items) == 53
    assert google.count("batchCreate") == 2


@pytest.mark.req("REQ-GOOGLE-006", "REQ-LOCK-002")
def test_locked_and_trashed_items_never_leave(accounts, google, library):
    ids = add(library, "A/a.jpg", "A/lock.jpg", "A/bin.jpg", "A/late.jpg")
    connect(accounts.ana)
    accounts.unlock(accounts.ana)
    accounts.ana.post("/api/media/lock", json={"ids": [ids[1]]})
    accounts.ana.post(f"/api/media/{ids[2]}/trash")
    out = accounts.ana.post("/api/google/export", json={"ids": ids, "dry_run": True}).get_json()
    assert (out["queued"], out["unavailable"]) == (2, 2)
    # Locked after it was queued, before it was sent.
    uid = accounts.ana.get("/api/auth/state").get_json()["user"]["id"]
    with chitra.app.app_context():
        gp.queue_export(uid, ids, 0, False)
    library.set(ids[3], private_to=uid)
    gp.start_export(uid)
    wait(gp._exports[uid])
    assert [i["name"] for i in google.items] == ["a.jpg"]


@pytest.mark.req("REQ-GOOGLE-007")
def test_an_album_is_mirrored_and_items_already_there_are_only_added(client, google, library):
    ids = add(library, "A/a.jpg", "A/b.jpg")
    connect(client)
    client.post("/api/google/export", json={"ids": ids[:1]})
    wait(gp._exports[0])
    aid = client.post("/api/user_albums", json={"name": "Ooty trip", "media_ids": ids}).get_json()["album"]["id"]
    client.post("/api/google/export", json={"album_id": aid})
    assert wait(gp._exports[0])["state"] == "done"
    (album,) = google.albums.values()
    assert album["title"] == "Ooty trip" and set(album["items"]) == {i["id"] for i in google.items}
    assert len(google.items) == 2
    # The album was deleted in Google Photos: it is made again.
    google.albums.clear()
    new = add(library, "A/c.jpg", size=(80, 60))
    client.post(f"/api/user_albums/{aid}/items", json={"ids": new})
    client.post("/api/google/export", json={"album_id": aid})
    assert wait(gp._exports[0])["state"] == "done"
    assert [len(a["items"]) for a in google.albums.values()] == [3]      # with what was in it before
    assert len(google.items) == 3


@pytest.mark.req("REQ-GOOGLE-005")
def test_a_big_file_goes_on_where_the_connection_broke(client, google, library, monkeypatch):
    monkeypatch.setattr(gp, "RESUMABLE_FROM", 1000)
    monkeypatch.setattr(gp, "CHUNK", 4096)
    library.photo("A/big.jpg", size=(900, 700), quality=95)
    with library.path("A/big.jpg").open("ab") as f:
        f.write(os.urandom(30000))
    library.scan()
    connect(client)
    google.break_chunk_at = 8192
    client.post("/api/google/export", json={"ids": [library.id("big.jpg")]})
    assert wait(gp._exports[0])["state"] == "done"
    assert google.break_chunk_at is None
    assert google.items[0]["bytes"] == library.path("A/big.jpg").read_bytes()


@pytest.mark.req("REQ-GOOGLE-008")
def test_hiccups_are_retried_and_the_daily_limit_waits(client, google, library):
    ids = add(library, "A/a.jpg")
    connect(client)
    google.fail_next("/v1/uploads", 503, 2)
    google.fail_next("batchCreate", 429, 1)
    client.post("/api/google/export", json={"ids": ids})
    assert wait(gp._exports[0])["state"] == "done" and len(google.items) == 1
    more = add(library, "A/b.jpg", size=(70, 50))
    google.fail_next("/v1/uploads", 429, 3)
    client.post("/api/google/export", json={"ids": more})
    info = wait(gp._exports[0], "waiting")
    assert "limit" in info["error"]
    assert client.get("/api/google/status").get_json()["export"]["pending"] == 1
    gp.start_export(0)                                # "try now"
    assert wait(gp._exports[0])["state"] == "done" and len(google.items) == 2


@pytest.mark.req("REQ-GOOGLE-008")
def test_one_bad_file_does_not_stop_the_rest_and_a_full_account_does(client, google, library):
    ids = add(library, "A/a.jpg", "A/bad.jpg", "A/c.jpg")
    connect(client)
    google.item_status["bad.jpg"] = {"code": 3, "message": "Failed: unsupported"}
    client.post("/api/google/export", json={"ids": ids})
    wait(gp._exports[0])
    ex = client.get("/api/google/status").get_json()["export"]
    assert (ex["done"], ex["failed"]) == (2, 1)
    assert ex["failures"] == [{"name": "bad.jpg", "error": "Failed: unsupported"}]
    google.item_status["bad.jpg"] = {"code": 8, "message": "no storage"}
    client.post("/api/google/export/retry")
    info = wait(gp._exports[0])
    assert info["state"] == "error" and "no room" in info["error"]
    assert client.get("/api/google/status").get_json()["export"]["pending"] == 1      # nothing lost


@pytest.mark.req("REQ-GOOGLE-002", "REQ-GOOGLE-008")
def test_an_ended_connection_is_reported_and_the_queue_kept(client, google, library):
    ids = add(library, "A/a.jpg")
    connect(client)
    google.refresh_ok = False
    client.post("/api/google/export", json={"ids": ids})
    info = wait(gp._exports[0])
    assert info["state"] == "error" and "connect again" in info["error"]
    s = client.get("/api/google/status").get_json()
    assert not s["connected"] and s["export"]["pending"] == 1
    google.refresh_ok = True
    connect(client)
    gp.resume_exports()                               # as after a restart
    assert wait(gp._exports[0])["state"] == "done" and len(google.items) == 1


@pytest.mark.req("REQ-GOOGLE-002")
def test_the_token_goes_to_google_only():
    for url in ("https://evil.org/x", "http://photoslibrary.googleapis.com/", "https://googleapis.com.evil.org/",
                "https://evilgoogle.com/", "file:///etc/passwd"):
        assert not gp._trusted(url), url
        with pytest.raises(gp.GoogleError):
            gp._open("GET", url)
    assert gp._trusted("https://lh3.googleusercontent.com/abc=d")


# ---------- picking ----------

@pytest.mark.req("REQ-GOOGLE-009")
def test_picked_items_arrive_once_with_their_date(client, google, library):
    connect(client)
    r = client.post("/api/google/pick").get_json()
    assert r["url"] == "https://photos.google.com/picker/pick1/autoclose"
    wait(gp._picks[0], "picking")
    video = support.video(library.root / "v.mp4").read_bytes()
    google.picked = [
        google.pickable("exif.jpg", support.jpeg_bytes(color=(1, 2, 3), taken="2019:02:03 04:05:06"), "image/jpeg"),
        google.pickable("plain.jpg", support.jpeg_bytes(color=(3, 2, 1)), "image/jpeg"),
        google.pickable("CLIP.MOV", video, "video/mp4", video=True, videoMetadata={"processingStatus": "READY"}),
        google.pickable("busy.mp4", video, "video/mp4", video=True, videoMetadata={"processingStatus": "PROCESSING"}),
    ]
    info = wait(gp._picks[0])
    assert (info["state"], info["total"], info["added"], info["failed"]) == ("done", 4, 3, 1), info
    rows = {r["name"]: r for r in library.rows("SELECT * FROM media")}
    assert set(rows) == {"exif.jpg", "plain.jpg", "CLIP.mp4"}
    assert time.localtime(rows["exif.jpg"]["taken_at"]).tm_year == 2019
    assert rows["plain.jpg"]["taken_at"] == 1620284889
    assert "Google Photos/2021/05-May" in rows["plain.jpg"]["path"]
    # They show among the photos, not only under "Recently uploaded".
    assert client.get("/api/media").get_json()["total"] == 3
    assert google.deleted_sessions == ["pick1"]
    assert list((library.media / "uploads" / ".incoming").iterdir()) == []
    downloads = google.count("/media/")
    client.post("/api/google/pick")
    assert wait(gp._picks[0])["duplicate"] == 3
    assert google.count("/media/") == downloads


@pytest.mark.req("REQ-GOOGLE-010")
def test_googles_copy_of_a_photo_we_have_is_not_added_beside_it(client, google, library):
    library.photo("A/IMG_1.jpg", size=(400, 300), taken="2020:01:02 03:04:05", gps=(12.9, 77.5))
    library.photo("A/IMG_2.jpg", size=(40, 30), taken="2020:01:02 03:04:09")
    library.scan()
    connect(client)
    client.post("/api/google/pick")
    google.picked = [
        google.pickable("IMG_1.jpg", support.jpeg_bytes(size=(400, 300), color=(9, 9, 9), taken="2020:01:02 03:04:05"), "image/jpeg"),
        google.pickable("IMG_2.jpg", support.jpeg_bytes(size=(400, 300), taken="2020:01:02 03:04:09"), "image/jpeg")]
    info = wait(gp._picks[0])
    assert (info["duplicate"], info["added"]) == (1, 1)       # ours was the small one: keep both


# ---------- Takeout ----------

def side(taken=1500000000, lat=0.0, lng=0.0, **kw):
    return json.dumps({"title": "x", "photoTakenTime": {"timestamp": str(taken)},
                       "geoData": {"latitude": lat, "longitude": lng}, **kw}).encode()


def put_archive(library, name, files):
    d = library.media / ".google-takeout"
    d.mkdir(exist_ok=True)
    if name.endswith(".zip"):
        with zipfile.ZipFile(d / name, "w") as z:
            for n, b in files.items():
                z.writestr(n, b)
    else:
        with tarfile.open(d / name, "w:gz") as t:
            for n, b in files.items():
                ti = tarfile.TarInfo(n)
                ti.size = len(b)
                t.addfile(ti, io.BytesIO(b))


def run_takeout(client):
    r = client.post("/api/google/takeout/import")
    assert r.status_code == 200, r.data
    return wait(gp._takeout)


Y = "Takeout/Google Photos/Photos from 2017/"
A = "Takeout/Google Photos/Ooty/"


@pytest.mark.req("REQ-GOOGLE-011", "REQ-GOOGLE-012")
@pytest.mark.parametrize("ext", [".zip", ".tgz"])
def test_takeout_brings_dates_places_albums_and_favourites(client, google, library, ext):
    a, b = support.jpeg_bytes(color=(1, 1, 1)), support.jpeg_bytes(color=(2, 2, 2), taken="2016:01:01 00:00:00")
    # The details of a.jpg are in the other archive.
    put_archive(library, "t-001" + ext, {Y + "a.jpg": a, Y + "b.jpg": b, A + "a.jpg": a, "Takeout/Drive/c.jpg": a + b"x",
                                         Y + "raw.dng": b"raw"})
    put_archive(library, "t-002" + ext, {
        Y + "a.jpg.supplemental-metadata.json": side(lat=12.5, lng=77.5, favorited=True),
        Y + "b.jpg.json": side(archived=True), A + "metadata.json": b'{"title": "Ooty trip"}'})
    info = run_takeout(client)
    assert (info["state"], info["added"], info["duplicate"], info["failed"]) == ("done", 2, 1, 0), info
    assert info["unsupported"] == {".dng": 1}
    rows = {r["name"]: r for r in library.rows("SELECT * FROM media")}
    assert set(rows) == {"a.jpg", "b.jpg"}
    assert (rows["a.jpg"]["taken_at"], rows["a.jpg"]["lat"], rows["a.jpg"]["lng"]) == (1500000000, 12.5, 77.5)
    assert time.localtime(rows["b.jpg"]["taken_at"]).tm_year == 2016          # the photo's own date wins
    assert rows["b.jpg"]["archived"] == 1
    assert library.rows("SELECT media_id FROM favorites") == [{"media_id": rows["a.jpg"]["id"]}]
    (album,) = client.get("/api/user_albums").get_json()
    assert (album["name"], album["count"]) == ("Ooty trip", 1)
    # A rescan keeps all of it; importing again adds nothing.
    library.scan()
    assert {r["name"]: (r["taken_at"], r["lat"]) for r in library.rows("SELECT * FROM media")}["a.jpg"] == (1500000000, 12.5)
    assert run_takeout(client)["added"] == 0
    assert len(client.get("/api/user_albums").get_json()) == 1


@pytest.mark.req("REQ-GOOGLE-013", "REQ-LOCK-002")
def test_locked_and_deleted_photos_of_google_stay_out(client, google, library):
    ids = add(library, "A/mine.jpg")
    client.post(f"/api/media/{ids[0]}/trash")
    put_archive(library, "t.zip", {
        Y + "l.jpg": support.jpeg_bytes(color=(5, 5, 5)), Y + "l.jpg.json": side(inLockedFolder=True),
        Y + "t.jpg": support.jpeg_bytes(color=(6, 6, 6)), Y + "t.jpg.json": side(trashed=True),
        Y + "again.jpg": library.path("A/mine.jpg").read_bytes()})
    info = run_takeout(client)
    assert (info["skipped_locked"], info["skipped_trashed"], info["in_trash"], info["added"]) == (1, 1, 1, 0)
    assert library.row(ids[0])["trashed_at"]


@pytest.mark.req("REQ-GOOGLE-013", "REQ-SEC-001")
def test_hostile_and_broken_archives(client, google, library):
    good = support.jpeg_bytes(color=(7, 7, 7))
    put_archive(library, "a.zip", {"Takeout/Google Photos/../../../../evil.jpg": good,
                                   "Takeout/Google Photos/X/.hidden.jpg": good,
                                   "Takeout/Google Photos/X/.hidden.jpg.json": side(),
                                   "Takeout/Google Photos/X/maybe-locked.jpg": good + b"1",
                                   "Takeout/Google Photos/X/n.json": b"[" * 5000,
                                   "Takeout/Google Photos/X/album.json": b'{"title": 5}'})
    (library.media / ".google-takeout" / "b.zip").write_bytes(b"not a zip")
    whole = io.BytesIO()
    with tarfile.open(fileobj=whole, mode="w:gz") as t:
        ti = tarfile.TarInfo(Y + "z.jpg")
        data = os.urandom(90000)
        ti.size = len(data)
        t.addfile(ti, io.BytesIO(data))
    (library.media / ".google-takeout" / "c.tgz").write_bytes(whole.getvalue()[:40000])
    info = run_takeout(client)
    assert info["state"] == "done" and info["added"] == 1, info
    # maybe-locked.jpg: its details may have been in the part that is broken.
    # And z.jpg is itself the picture that breaks off.
    assert info["failed"] == 4 and any("maybe-locked" in e for e in info["errors"])
    assert any("b.zip" in e for e in info["errors"]) and any("c.tgz" in e for e in info["errors"])
    assert not list(library.root.glob("evil.jpg")) and not list(library.media.rglob("evil.jpg"))
    assert [r["name"] for r in library.rows("SELECT name FROM media")] == ["hidden.jpg"]


@pytest.mark.req("REQ-GOOGLE-014")
def test_an_archive_arrives_in_pieces_and_can_go_on(client, google, library):
    data = os.urandom(5000)
    url = "/api/google/takeout/files/takeout-1.zip"

    def send(offset, piece, total=len(data)):
        return client.post(f"{url}?offset={offset}&total={total}", data=piece, content_type="application/octet-stream")
    assert send(0, data[:2000]).get_json() == {"ok": True, "size": 2000, "complete": False}
    r = send(0, data[:2000])                          # the answer got lost, the browser starts over
    assert (r.status_code, r.get_json()["size"]) == (409, 2000)
    assert client.get("/api/google/status").get_json()["takeout"]["archives"] == \
        [{"name": "takeout-1.zip", "size": 2000, "complete": False}]
    assert client.post("/api/google/takeout/import").status_code == 400      # not whole yet
    assert send(2000, data[2000:] + b"more").status_code == 400
    assert send(2000, data[2000:]).get_json()["complete"]
    assert (library.media / ".google-takeout" / "takeout-1.zip").read_bytes() == data
    for bad in ("x.jpg", "..zip", ".a.zip", "%2e%2e%2fx.zip"):
        assert client.post(f"/api/google/takeout/files/{bad}?offset=0&total=3", data=b"abc").status_code in (400, 404)
    library.photo("A/keep.jpg")
    library.scan()
    assert client.post("/api/google/takeout/clear").get_json()["deleted"] == 1
    assert library.path("A/keep.jpg").exists()


@pytest.mark.req("REQ-GOOGLE-014")
def test_a_full_disk_stops_the_import_before_it_writes(client, google, library, monkeypatch):
    put_archive(library, "t.zip", {Y + "a.jpg": support.jpeg_bytes()})
    monkeypatch.setattr(gp, "SPARE_DISK", 1 << 60)
    info = run_takeout(client)
    assert info["state"] == "error" and "space" in info["error"]
    assert library.rows("SELECT * FROM media") == []


@pytest.mark.req("REQ-GOOGLE-003", "REQ-RO-001")
def test_works_on_a_read_only_library_like_uploads_do(client, google, library, monkeypatch):
    monkeypatch.setattr(chitra, "READ_ONLY", True)
    put_archive(library, "t.zip", {Y + "a.jpg": support.jpeg_bytes()})
    assert run_takeout(client)["added"] == 1


# ---------- from the first review ----------

@pytest.mark.req("REQ-GOOGLE-010", "REQ-GOOGLE-011")
def test_a_takeout_original_is_kept_beside_googles_poorer_copy(client, google, library):
    connect(client)
    client.post("/api/google/pick")
    google.picked = [google.pickable("IMG_9.jpg", support.jpeg_bytes(size=(400, 300), taken="2020:01:02 03:04:05"), "image/jpeg")]
    assert wait(gp._picks[0])["added"] == 1
    put_archive(library, "t.zip", {Y + "IMG_9.jpg": support.jpeg_bytes(size=(400, 300), taken="2020:01:02 03:04:05", gps=(12.5, 77.5))})
    assert run_takeout(client)["added"] == 1
    assert len(library.rows("SELECT * FROM media WHERE lat IS NOT NULL")) == 1


@pytest.mark.req("REQ-GOOGLE-012", "REQ-GOOGLE-013")
def test_exports_of_two_people_do_not_mix(client, google, library):
    one, two, three = (support.jpeg_bytes(color=(i, 200, i)) for i in (1, 60, 120))
    put_archive(library, "takeout-20260101T000000Z-001.zip", {
        Y + "IMG_1.jpg": one, Y + "IMG_1.jpg.json": side(1500000000, 12.0, 77.0),
        Y + "IMG_2.jpg": three, Y + "IMG_2.jpg.json": side(1500000000)})
    put_archive(library, "takeout-20260202T000000Z-001.zip", {
        Y + "IMG_1.jpg": two, Y + "IMG_1.jpg.json": side(1400000000, 13.0, 78.0),
        Y + "IMG_2.jpg": two + b"x", Y + "IMG_2.jpg.json": side(1500000000, inLockedFolder=True)})
    info = run_takeout(client)
    assert (info["added"], info["skipped_locked"], info["duplicate"]) == (3, 1, 0), info
    got = sorted((r["taken_at"], r["lat"]) for r in library.rows("SELECT * FROM media WHERE name LIKE 'IMG_1%'"))
    assert got == [(1400000000, 13.0), (1500000000, 12.0)]


@pytest.mark.req("REQ-GOOGLE-006", "REQ-LOCK-002")
@pytest.mark.parametrize("when", ["/v1/uploads", "batchCreate"])
def test_a_photo_locked_while_it_is_sent_is_not_published(client, google, library, when):
    ids = add(library, "A/a.jpg", "A/b.jpg")
    connect(client)
    if when == "batchCreate":
        google.fail_next("batchCreate", 429)          # locked while the create call waits its turn
    google.hooks[when] = lambda: library.set(ids[1], private_to=7)
    client.post("/api/google/export", json={"ids": ids})
    wait(gp._exports[0])
    assert "b.jpg" not in [i["name"] for i in google.items]
    assert library.rows("SELECT status FROM google_exports WHERE media_id = ?", (ids[1],)) == [{"status": "skipped"}]


@pytest.mark.req("REQ-GOOGLE-002", "REQ-GOOGLE-004")
def test_another_google_account_starts_afresh_and_the_same_one_goes_on(client, google, library):
    ids = add(library, "A/a.jpg")
    connect(client)
    client.post("/api/google/export", json={"ids": ids})
    wait(gp._exports[0])
    client.post("/api/google/disconnect")
    connect(client)
    assert client.post("/api/google/export", json={"ids": ids}).get_json()["already_sent"] == 1
    google.sub = "person-2"
    client.post("/api/google/disconnect")
    connect(client)
    assert client.post("/api/google/export", json={"ids": ids}).get_json()["queued"] == 1
    wait(gp._exports[0])
    assert len(google.items) == 2


@pytest.mark.req("REQ-GOOGLE-013")
def test_odd_entries_and_a_damaged_json_cost_only_themselves(client, google, library, monkeypatch):
    pics = {n: support.jpeg_bytes(color=(i * 40, 9, 200)) for i, n in enumerate(("a.jpg", "b.jpg", "c.jpg"))}
    put_archive(library, "t.zip", {**{Y + n: b for n, b in pics.items()},
                                   Y + "a.jpg.json": side(1e30), Y + "b.jpg.json": side(inLockedFolder=True) + b" " * 50})
    p = library.media / ".google-takeout" / "t.zip"
    raw = p.read_bytes()
    at = raw.index(b'"inLockedFolder"')
    p.write_bytes(raw[:at] + b"X" + raw[at + 1:])                  # CRC of one JSON is wrong now
    put_archive(library, "u.tgz", {Y + "bad\udcff.jpg": support.jpeg_bytes(color=(1, 250, 1))})
    info = run_takeout(client)
    assert info["state"] == "done" and info["total"] == info["done"] == 4, info
    # b.jpg might be a locked one: held back and said so, not let in.
    assert (info["added"], info["failed"]) == (3, 1) and "b.jpg" in info["errors"][0]
    real = gp.store_file
    monkeypatch.setattr(gp, "store_file", lambda tmp, name, **k: 1 / 0 if name == "x.jpg" else real(tmp, name, **k))
    put_archive(library, "v.zip", {Y + "x.jpg": b"1", Y + "y.jpg": support.jpeg_bytes(color=(77, 77, 0))})
    info = run_takeout(client)
    assert info["state"] == "done" and info["added"] == 1 and any("x.jpg" in e for e in info["errors"])


@pytest.mark.req("REQ-GOOGLE-003")
def test_deleting_a_user_does_not_block_the_library_while_google_is_slow(accounts, google, library):
    ids = add(library, "A/a.jpg")
    connect(accounts.kit, admin=accounts.ana)
    seen = []

    def write():
        conn = library.connect()
        conn.execute("PRAGMA busy_timeout=200")
        try:
            conn.execute("UPDATE media SET archived = 0 WHERE id = ?", ids)
            conn.commit()
            seen.append("ok")
        except Exception as e:
            seen.append(str(e))
        conn.close()
    google.hooks["/revoke"] = write
    kit = [u for u in accounts.ana.get("/api/users").get_json() if u["name"] == "kit"][0]["id"]
    accounts.ana.delete(f"/api/users/{kit}")
    assert seen == ["ok"]


@pytest.mark.req("REQ-GOOGLE-008")
def test_trouble_at_the_token_address_loses_nothing(client, google, library):
    ids = add(library, "A/a.jpg", "A/b.jpg")
    connect(client)
    google.token_status = [(503, "busy")]
    client.post("/api/google/export", json={"ids": ids[:1]})
    assert wait(gp._exports[0])["state"] == "done"
    gp._access.clear()
    google.token_status = [(401, "invalid_client")] * 5
    client.post("/api/google/export", json={"ids": ids})
    info = wait(gp._exports[0])
    assert info["state"] == "error" and "client" in info["error"]
    assert client.get("/api/google/status").get_json()["export"]["pending"] == 1


@pytest.mark.req("REQ-GOOGLE-003")
def test_a_slow_picker_start_holds_up_nobody_else(client, google, library):
    import threading
    ids = add(library, "A/a.jpg")
    connect(client)
    go = threading.Event()
    google.hooks["/v1/sessions"] = lambda: go.wait(5)
    t = threading.Thread(target=lambda: chitra.app.test_client().post("/api/google/pick"))
    t.start()
    try:
        time.sleep(0.1)
        t0 = time.time()
        client.post("/api/google/export", json={"ids": ids})
        assert time.time() - t0 < 2
        assert wait(gp._exports[0])["state"] == "done"
    finally:
        go.set()
        t.join()


@pytest.mark.req("REQ-GOOGLE-009")
def test_downloads_that_break_off_or_expire_are_fetched_again(client, google, library):
    connect(client)
    client.post("/api/google/pick")
    google.fail_next("=d", 403)
    items = [google.pickable(f"p{i}.jpg", support.jpeg_bytes(color=(i, i, 200)), "image/jpeg") for i in range(5)]
    google.cut = {k for k in list(google.media)[2:4]}
    google.short = {list(google.media)[4]}
    google.picked = items
    info = wait(gp._picks[0])
    assert (info["state"], info["added"], info["failed"], info["done"], info["total"]) == ("done", 5, 0, 5, 5), info
    whole = {data for data, _ in google.media.values()}
    assert {chitra.Path(r["path"]).read_bytes() for r in library.rows("SELECT path FROM media")} == whole


@pytest.mark.req("REQ-GOOGLE-002")
def test_a_redirect_away_from_google_is_not_followed(client, google, library):
    connect(client)
    client.post("/api/google/pick")
    google.redirect = "https://evil.example/x"
    google.picked = [google.pickable("p.jpg", support.jpeg_bytes(), "image/jpeg")]
    info = wait(gp._picks[0])
    assert info["added"] == 0 and any("redirect" in e for e in [*info["errors"], info["error"] or ""])


@pytest.mark.req("REQ-GOOGLE-005")
@pytest.mark.parametrize("how", ["final", "active"])
def test_a_lost_answer_to_the_last_piece(client, google, library, monkeypatch, how):
    monkeypatch.setattr(gp, "RESUMABLE_FROM", 100)
    monkeypatch.setattr(gp, "CHUNK", 1 << 20)
    ids = add(library, "A/a.jpg")
    connect(client)
    google.lose_final = how
    client.post("/api/google/export", json={"ids": ids})
    assert wait(gp._exports[0])["state"] == "done"
    assert [i["bytes"] for i in google.items] == [library.path("A/a.jpg").read_bytes()]


@pytest.mark.req("REQ-GOOGLE-008")
def test_stop_remembers_what_was_sent_and_drops_the_rest(client, google, library, monkeypatch):
    monkeypatch.setattr(gp, "BATCH_ITEMS", 1)
    ids = add(library, "A/a.jpg", "A/b.jpg", "A/c.jpg")
    connect(client)
    google.hooks["batchCreate"] = lambda: chitra.app.test_client().post("/api/google/export/cancel")
    client.post("/api/google/export", json={"ids": ids})
    assert wait(gp._exports[0])["state"] == "cancelled"
    assert len(google.items) == 1
    google.hooks.clear()
    d = client.post("/api/google/export", json={"ids": ids}).get_json()
    assert (d["already_sent"], d["queued"]) == (1, 2)
    wait(gp._exports[0])
    assert sorted(i["name"] for i in google.items) == ["a.jpg", "b.jpg", "c.jpg"]


@pytest.mark.req("REQ-GOOGLE-007")
def test_a_photo_deleted_in_google_does_not_split_the_album(client, google, library):
    ids = add(library, "A/a.jpg", "A/b.jpg", "A/c.jpg")
    connect(client)
    client.post("/api/google/export", json={"ids": ids})
    wait(gp._exports[0])
    google.items = [i for i in google.items if i["name"] != "b.jpg"]
    aid = client.post("/api/user_albums", json={"name": "Ooty", "media_ids": ids}).get_json()["album"]["id"]
    client.post("/api/google/export", json={"album_id": aid})
    assert wait(gp._exports[0])["state"] == "done"
    assert [len(a["items"]) for a in google.albums.values()] == [3]
    assert sorted(i["name"] for i in google.items) == ["a.jpg", "b.jpg", "c.jpg"]


@pytest.mark.req("REQ-GOOGLE-004")
def test_an_album_and_the_same_photo_alone_upload_it_once(client, google, library):
    ids = add(library, "A/a.jpg")
    connect(client)
    aid = client.post("/api/user_albums", json={"name": "Ooty", "media_ids": ids}).get_json()["album"]["id"]
    with chitra.app.app_context():
        gp.queue_export(0, ids, aid, False)
        gp.queue_export(0, ids, 0, False)
    gp.start_export(0)
    wait(gp._exports[0])
    assert len(google.items) == 1 and google.count("/v1/uploads") == 1


@pytest.mark.req("REQ-GOOGLE-007")
def test_an_album_deleted_or_locked_here_before_sending_is_not_made_there(client, google, library):
    ids = add(library, "A/a.jpg")
    connect(client)
    aid = client.post("/api/user_albums", json={"name": "Ooty", "media_ids": ids}).get_json()["album"]["id"]
    with chitra.app.app_context():
        gp.queue_export(0, ids, aid, False)
    library.execute("UPDATE albums SET private_to = 7")
    gp.start_export(0)
    assert wait(gp._exports[0])["state"] == "done"
    assert google.albums == {} and google.items == []


@pytest.mark.req("REQ-GOOGLE-013", "REQ-SHARE-001")
def test_an_import_does_not_publish_through_a_shared_album(client, google, library):
    ids = add(library, "A/mine.jpg")
    aid = client.post("/api/user_albums", json={"name": "Family", "media_ids": ids}).get_json()["album"]["id"]
    client.post(f"/api/user_albums/{aid}/share")
    put_archive(library, "t.zip", {A + "a.jpg": support.jpeg_bytes(color=(3, 3, 99)), A + "metadata.json": b'{"title": "Family"}'})
    run_takeout(client)
    counts = {a["id"]: a["count"] for a in client.get("/api/user_albums").get_json()}
    assert counts.pop(aid) == 1 and list(counts.values()) == [1]
    (new,) = counts
    client.post(f"/api/user_albums/{new}/share")
    run_takeout(client)                               # already in an album of that name
    assert len(client.get("/api/user_albums").get_json()) == 2


@pytest.mark.req("REQ-GOOGLE-013", "REQ-LOCK-002")
def test_locked_items_stay_invisible_in_albums_and_failure_lists(client, google, library):
    ids = add(library, "A/secret.jpg")
    connect(client)
    google.item_status["secret.jpg"] = {"code": 3, "message": "no"}
    client.post("/api/google/export", json={"ids": ids})
    wait(gp._exports[0])
    assert len(client.get("/api/google/status").get_json()["export"]["failures"]) == 1
    library.set(ids[0], private_to=7)
    assert client.get("/api/google/status").get_json()["export"]["failures"] == []
    put_archive(library, "t.zip", {A + "s.jpg": library.path("A/secret.jpg").read_bytes(), A + "metadata.json": b'{"title": "Ooty"}',
                                   A + "s.jpg.json": side(favorited=True),
                                   "Takeout/Google Photos/Locked Folder/q.jpg": support.jpeg_bytes(color=(0, 0, 9))})
    info = run_takeout(client)
    assert (info["duplicate"], info["skipped_locked"], info["added"]) == (1, 1, 0)
    assert library.rows("SELECT * FROM album_media") == [] and library.rows("SELECT * FROM favorites") == []


@pytest.mark.req("REQ-GOOGLE-002")
def test_a_sign_in_expires(client, google):
    client.post("/api/google/client", json=CLIENT)
    q = begin(client)
    gp._flows[q["state"]]["expires"] = time.time() - 1
    r = client.get("/api/google/callback", query_string={"state": q["state"], "code": "good-code"})
    assert r.headers["Location"].endswith("=expired") and google.token_calls == []


@pytest.mark.req("REQ-GOOGLE-011", "REQ-GOOGLE-014")
def test_one_import_at_a_time_and_its_archives_stay_meanwhile(client, google, library, monkeypatch):
    import threading
    put_archive(library, "t.zip", {Y + f"{i}.jpg": support.jpeg_bytes(color=(i, 9, 9)) for i in range(3)})
    go, begun, real = threading.Event(), threading.Event(), gp.store_file
    monkeypatch.setattr(gp, "store_file", lambda *a, **k: (begun.set(), go.wait(10), real(*a, **k))[2])
    client.post("/api/google/takeout/import")
    try:
        assert begun.wait(5)
        assert client.post("/api/google/takeout/import").status_code == 409
        assert client.post("/api/google/takeout/clear").status_code == 409
        client.post("/api/google/takeout/cancel")
    finally:
        go.set()
    info = wait(gp._takeout)
    assert info["state"] == "cancelled" and info["added"] <= 1
    assert list((library.media / "uploads" / ".incoming").iterdir()) == []


@pytest.mark.req("REQ-GOOGLE-001")
def test_a_wrong_client_can_be_corrected(client, google, library):
    connect(client)
    client.post("/api/google/client", json={**CLIENT, "client_secret": "new"})
    assert client.get("/api/google/status").get_json()["connected"]
    client.post("/api/google/client", json={**CLIENT, "client_id": "9-z.apps.googleusercontent.com"})
    assert not client.get("/api/google/status").get_json()["connected"]      # it belonged to the old client


@pytest.mark.req("REQ-GOOGLE-008")
def test_a_cancel_is_never_slept_through():
    job = gp.Job(0)
    real = job.wake.clear
    job.wake.set()
    job.wake.clear = lambda: (job.cancel(), real())     # the cancel lands between waking and clearing
    with pytest.raises(gp.GoogleError):
        job.sleep(5)


@pytest.mark.req("REQ-GOOGLE-004", "REQ-GOOGLE-008")
def test_a_new_start_waits_for_the_stopped_job_to_end(client, google, library):
    import threading
    ids = add(library, "A/a.jpg")
    connect(client)
    go = threading.Event()
    old = gp._exports[0] = gp.Job(0).start(lambda job: go.wait(10))
    old.cancel()
    try:
        client.post("/api/google/export", json={"ids": ids})
        time.sleep(0.3)
        assert gp._exports[0] is not old and google.items == []
    finally:
        go.set()
    assert wait(gp._exports[0])["state"] == "done" and len(google.items) == 1


# ---------- from the second review ----------

@pytest.mark.req("REQ-GOOGLE-008")
@pytest.mark.parametrize("again", ["export", "export/retry"])
def test_sending_again_while_a_stopped_upload_still_runs_loses_nothing(client, google, library, monkeypatch, again):
    import threading
    ids = add(library, "A/a.jpg", "A/b.jpg")
    connect(client)
    if again == "export/retry":
        with chitra.app.app_context():
            gp.queue_export(0, ids, 0, False)
        library.execute("UPDATE google_exports SET status = 'failed'")
    go, real = threading.Event(), threading.Thread.join
    begun = threading.Event()
    google.hooks["/v1/uploads"] = lambda: (begun.set(), go.wait(10))
    client.post("/api/google/export", json={"ids": ids})
    monkeypatch.setattr(threading.Thread, "join", lambda self, t=None: real(self, 0.05 if t == 5 else t))
    try:
        assert begun.wait(5)
        client.post("/api/google/export/cancel")
        assert client.get("/api/google/status").get_json()["export"]["pending"] == 0
        if again == "export":
            assert client.post("/api/google/export", json={"ids": ids}).get_json()["queued"] == 2
        else:
            library.execute("UPDATE google_exports SET status = 'failed'")
            client.post("/api/google/export/retry")
    finally:
        go.set()
    assert wait(gp._exports[0])["state"] == "done"
    assert sorted(i["name"] for i in google.items) == ["a.jpg", "b.jpg"]


@pytest.mark.req("REQ-GOOGLE-012", "REQ-GOOGLE-013")
def test_a_part_added_later_completes_what_came_in_without_it(client, google, library):
    pics = {n: support.jpeg_bytes(color=(i * 30, 9, 9)) for i, n in enumerate(("a.jpg", "l.jpg", "t.jpg"))}
    put_archive(library, "takeout-20260101T000000Z-001.zip", {Y + n: b for n, b in pics.items()})
    assert run_takeout(client)["no_details"] == 3
    put_archive(library, "takeout-20260101T000000Z-002.zip", {
        Y + "a.jpg.json": side(1500000000, 12.5, 77.5, archived=True), Y + "l.jpg.json": side(inLockedFolder=True),
        Y + "t.jpg.json": side(trashed=True)})
    info = run_takeout(client)
    a = library.row(library.id("a.jpg"))
    assert (a["taken_at"], a["lat"], a["lng"], a["archived"]) == (1500000000, 12.5, 77.5, 1)
    # Already visible here: that has to be said, by name.
    assert info["failed"] == 2 and all(any(n in e for e in info["errors"]) for n in ("l.jpg", "t.jpg"))
    # What the user changes afterwards is theirs.
    library.set(a["id"], archived=0, taken_at=5.0)
    library.set(library.id("l.jpg"), private_to=7)
    client.post(f"/api/media/{library.id('t.jpg')}/trash")
    assert run_takeout(client)["failed"] == 0
    a = library.row(a["id"])
    assert (a["archived"], a["taken_at"]) == (0, 5.0)


@pytest.mark.req("REQ-GOOGLE-013", "REQ-GOOGLE-014")
def test_photos_wait_for_a_part_that_is_still_arriving(client, google, library):
    put_archive(library, "takeout-20260101T000000Z-001.zip", {
        Y + "a.jpg": support.jpeg_bytes(color=(1, 1, 1)), Y + "a.jpg.json": side(), Y + "b.jpg": support.jpeg_bytes(color=(2, 2, 2))})
    (library.media / ".google-takeout" / "takeout-20260101T000000Z-002.zip.part").write_bytes(b"PK")
    info = run_takeout(client)
    assert (info["added"], info["failed"]) == (1, 1) and "b.jpg" in info["errors"][0]


@pytest.mark.req("REQ-GOOGLE-013")
def test_a_disk_error_in_the_second_reading_is_reported(client, google, library, monkeypatch):
    put_archive(library, "t.zip", {Y + f"{i}.jpg": support.jpeg_bytes(color=(i, 9, 9)) for i in range(3)})
    real, calls = gp._entries, []

    def entries(path):
        calls.append(path)
        for n, e in enumerate(real(path)):
            if len(calls) == 2 and n == 1:
                raise OSError(5, "Input/output error")
            yield e
    monkeypatch.setattr(gp, "_entries", entries)
    info = run_takeout(client)
    assert info["added"] == 1 and info["failed"] == 1 and "t.zip" in info["errors"][0]


@pytest.mark.req("REQ-GOOGLE-002")
@pytest.mark.parametrize("ok", [True, False])
def test_an_answer_for_the_previous_connection_is_not_used(client, google, library, ok):
    connect(client)

    def reconnect():
        google.hooks.clear()
        gp._set_account(0, {"refresh_token": "RT2", "scopes": list(fake_google.ALL_SCOPES)})
    google.hooks["/token"] = reconnect
    if not ok:
        google.token_status = [(400, "invalid_grant")]
    assert gp._token(0) == "AT"
    assert [c.get("refresh_token") for c in google.token_calls[-2:]] == ["RT", "RT2"]
    assert gp._account(0)["refresh_token"] == "RT2"


@pytest.mark.req("REQ-GOOGLE-002")
def test_history_is_cleared_before_the_new_person_is_noted(client, google, library, monkeypatch):
    connect(client)
    google.sub = "person-2"
    monkeypatch.setattr(gp, "_clear_history", lambda uid: 1 / 0)
    q = begin(client)
    monkeypatch.setitem(chitra.app.config, "PROPAGATE_EXCEPTIONS", False)
    client.get("/api/google/callback", query_string={"state": q["state"], "code": "good-code"})
    assert gp._load_store()["people"]["0"] == "person-1"


@pytest.mark.req("REQ-GOOGLE-006")
def test_the_bytes_of_a_locked_photo_are_not_even_uploaded(client, google, library):
    ids = add(library, *[f"A/p{i}.jpg" for i in range(6)])
    connect(client)
    last = sorted(ids)[-2:]             # sent in this order, three side by side
    google.hooks["/v1/uploads"] = lambda: library.execute("UPDATE media SET private_to = 7 WHERE id IN (?, ?)", last)
    client.post("/api/google/export", json={"ids": ids})
    wait(gp._exports[0])
    assert google.count("/v1/uploads") == len(google.items) == 4


@pytest.mark.req("REQ-GOOGLE-007")
def test_an_album_google_keeps_refusing_does_not_go_round_in_circles(client, google, library):
    ids = add(library, "A/a.jpg", "A/b.jpg")
    connect(client)
    client.post("/api/google/export", json={"ids": ids})
    wait(gp._exports[0])
    aid = client.post("/api/user_albums", json={"name": "Ooty", "media_ids": ids}).get_json()["album"]["id"]
    google.fail_next(":batchAdd", 400, 1000)
    client.post("/api/google/export", json={"album_id": aid})
    assert wait(gp._exports[0])["state"] == "done"
    assert len(google.albums) == 2 and google.count(":batchAdd") < 10
