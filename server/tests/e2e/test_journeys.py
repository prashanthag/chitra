"""Whole user journeys over real HTTP against a real server process."""
import io
import socket
import time

import pytest

import app as chitra
import support

pytestmark = pytest.mark.e2e


def admin(server):
    with server.http() as c:
        c.post("/api/users", json={"name": "ana", "password": "ana-pass"})
        return c.post("/api/login", json={"name": "ana", "password": "ana-pass"}).json()["token"]


@pytest.mark.req("REQ-HASH-003", "REQ-UPLOAD-004", "REQ-UPLOAD-006", "REQ-AND-032", "REQ-IOS-011")
def test_phone_backup_cycle(live, tmp_path):
    """Pre-flight, upload what is new, and after a reinstall re-send nothing."""
    srv = live(seed=None)
    phone = [(f"IMG_{i:04d}.jpg", support.jpeg_bytes(size=(40 + i, 30), color=(30 * i, 90, 200 - 20 * i),
                                                    taken=f"2025:0{1 + i}:01 10:00:00")) for i in range(5)]
    with srv.http() as c:
        check = lambda: c.post("/api/upload/check", json={"files": [  # noqa: E731
            {"name": n, "size": len(b), "hash": chitra.quick_hash(io.BytesIO(b), len(b))} for n, b in phone]}).json()
        assert check()["exists"] == [False] * 5
        for n, b in phone:
            r = c.post("/api/upload", files={"file": (n, b, "image/jpeg")},
                       data={"device": "Pixel 8", "device_make": "Google", "folder": "Camera"}).json()
            assert r["items"][0]["indexed"] is True
        assert check()["exists"] == [True] * 5                  # a reinstall re-sends nothing
        feed = c.get("/api/media?album=uploads&sort=added").json()["items"]
        assert [i["name"] for i in feed] == [n for n, _ in reversed(phone)]
        folders = [a for a in c.get("/api/albums").json() if a.get("folder")]
        assert folders == [{"album": "uploads", "folder": "Camera", "device": "Pixel 8", "count": 5, "cover": feed[0]["id"]}]


@pytest.mark.req("REQ-SCAN-004", "REQ-LOCK-001", "REQ-AUTH-002")
def test_everything_survives_a_restart(server):
    tok = admin(server)
    beach = server.id("beach.jpg")
    with server.http(tok) as c:
        c.post(f"/api/media/{beach}/favorite")
        aid = c.post("/api/user_albums", json={"name": "Keep", "media_ids": [beach]}).json()["album"]["id"]
        c.post("/api/media/lock", json={"ids": [server.id("party.jpg")]})
    server.restart()
    with server.http(tok) as c:
        assert c.get("/api/auth/state").json()["user"]["name"] == "ana"
        assert [i["id"] for i in c.get("/api/media?favorites=1").json()["items"]] == [beach]
        assert c.get(f"/api/user_albums/{aid}").json()["count"] == 1
        assert "party.jpg" not in [i["name"] for i in c.get("/api/media?per_page=200").json()["items"]]
        assert server.id("beach.jpg") == beach


@pytest.mark.req("REQ-LOCK-004")
def test_locked_folder_relocks_after_idle_time(live):
    srv = live(env={"UNLOCK_IDLE_SECONDS": "2"})
    tok = admin(srv)
    secret = srv.id("beach.jpg")
    with srv.http(tok) as c:
        c.post("/api/media/lock", json={"ids": [secret]})
        assert c.post("/api/locked/unlock", json={"password": "ana-pass"}).status_code == 200
        for _ in range(3):                                   # use keeps it open
            assert c.get(f"/api/media/{secret}/thumb").status_code == 200
            time.sleep(1.2)
        time.sleep(2.5)                                      # idle: closes
        assert c.get(f"/api/media/{secret}/thumb").status_code == 404
        assert c.get("/api/media?locked=1").status_code == 401


@pytest.mark.req("REQ-UPLOAD-007")
def test_an_interrupted_upload_leaves_nothing_behind(server):
    before = server.health()["items_indexed"]
    body = b"--XX\r\nContent-Disposition: form-data; name=\"file\"; filename=\"cut.jpg\"\r\n" \
           b"Content-Type: image/jpeg\r\n\r\n" + b"\xff\xd8" + b"x" * 50_000
    head = (f"POST /api/upload HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: multipart/form-data; boundary=XX\r\n"
            f"Content-Length: {len(body) + 500_000}\r\n\r\n").encode()
    s = socket.create_connection(("127.0.0.1", server.port))
    s.sendall(head + body)
    s.close()                                                # the phone lost Wi-Fi
    time.sleep(1)
    assert server.health()["items_indexed"] == before
    assert not list((server.media / "uploads").rglob("cut*")) if (server.media / "uploads").exists() else True


@pytest.mark.req("REQ-AUTH-002", "REQ-AUTH-007")
def test_a_revoked_session_just_asks_to_sign_in_again(server):
    tok = admin(server)
    server.db("DELETE FROM sessions")
    with server.http(tok) as c:
        assert c.get("/api/media").status_code == 401
    with server.http() as c:
        tok2 = c.post("/api/login", json={"name": "ana", "password": "ana-pass"}).json()["token"]
    with server.http(tok2) as c:
        assert c.get("/api/media").status_code == 200


@pytest.mark.req("REQ-SHARE-001", "REQ-SHARE-002", "REQ-SHARE-003")
def test_share_lifecycle_for_a_stranger(server):
    tok = admin(server)
    beach = server.id("beach.jpg")
    with server.http(tok) as c:
        t = c.post(f"/api/media/{beach}/share").json()["token"]
        aid = c.post("/api/user_albums", json={"name": "Trip", "media_ids": [beach, server.id("waves.mp4")]}).json()["album"]["id"]
        at = c.post(f"/api/user_albums/{aid}/share").json()["token"]
    with server.http() as stranger:                          # no account at all
        assert stranger.get(f"/s/{t}/file").content == (server.media / "Pixel 8/2024/06-Jun/beach.jpg").read_bytes()
        page = stranger.get(f"/s/a/{at}").text
        assert "2 items" in page and "Trip" in page
        assert stranger.get("/api/media").status_code == 401
    with server.http(tok) as c:
        c.delete(f"/api/media/{beach}/share")
        c.delete(f"/api/user_albums/{aid}/share")
    with server.http() as stranger:
        assert stranger.get(f"/s/{t}/file").status_code == 404 and stranger.get(f"/s/a/{at}").status_code == 404


@pytest.mark.req("REQ-VIDEO-001", "REQ-VIDEO-002", "REQ-VIDEO-003")
def test_video_playback_over_real_http(server, tmp_path):
    waves, flight = server.id("waves.mp4"), server.id("flight.mkv")
    with server.http(follow_redirects=True) as c:
        r = c.get(f"/api/media/{waves}/play", headers={"Range": "bytes=0-1023"})
        assert r.status_code == 206 and len(r.content) == 1024 and str(r.url).endswith("/full")
        r = c.get(f"/api/media/{flight}/play")                 # mpeg4 in mkv: transcoded
        assert str(r.url).endswith("/stream.mp4") and r.headers.get("transfer-encoding") == "chunked"
        out = tmp_path / "t.mp4"
        out.write_bytes(r.content)
        assert [s["codec_name"] for s in support.ffprobe(out)["streams"]] == ["h264"]


@pytest.mark.req("REQ-PERF-001")
def test_keep_alive_is_on(server):
    import http.client
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    for _ in range(5):
        conn.request("GET", "/api/health")
        r = conn.getresponse()
        r.read()
        assert r.status == 200 and r.getheader("Connection", "").lower() != "close"
    conn.close()
