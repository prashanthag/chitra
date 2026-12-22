"""A Locked item is invisible and untouchable for everyone but its owner,
other admins included, by every route."""
import io
import time

import numpy as np
import pytest

import app as chitra
import face_indexer
import support


@pytest.fixture
def secret(accounts, library):
    library.photo("Family/secret.jpg", make="Apple", model="iPhone 13", gps=(10.0, 20.0))
    library.photo("Family/public.jpg", make="Apple", model="iPhone 13")
    library.scan()
    sid = library.id("secret.jpg")
    with library.connect() as c:
        face_indexer.ensure_schema(c)
    library.execute("INSERT INTO faces (id, media_id, bbox, score, embedding, cluster_id) VALUES (1, ?, '1,1,30,30', 0.99, ?, 1)",
                    (sid, np.ones(4, np.float32).tobytes()))
    library.execute("INSERT INTO clusters (id, name, count, rep_face_id) VALUES (1, 'Ana', 1, 1)")
    assert accounts.ana.post("/api/media/lock", json={"ids": [sid]}).get_json()["locked"] == 1
    return sid


PER_ITEM = ["", "/thumb", "/preview", "/full", "/play", "/stream.mp4", "/passport"]


@pytest.mark.req("REQ-LOCK-003")
@pytest.mark.parametrize("suffix", PER_ITEM)
def test_per_item_reads_are_404_for_everyone_else(accounts, secret, suffix):
    for c in (accounts.ben, accounts.kit):
        assert c.get(f"/api/media/{secret}{suffix}").status_code == 404
    assert accounts.ana.get(f"/api/media/{secret}{suffix}").status_code == 404          # owner, still locked
    accounts.unlock(accounts.ana)
    assert accounts.ana.get(f"/api/media/{secret}").status_code == 200


@pytest.mark.req("REQ-LOCK-003", "REQ-LOCK-007")
@pytest.mark.parametrize("suffix", ["/favorite", "/trash", "/restore", "/archive", "/share", "/edit", "/rotate"])
def test_per_item_writes_are_404_for_other_admins(accounts, secret, suffix):
    assert accounts.ben.post(f"/api/media/{secret}{suffix}", json={}).status_code == 404


@pytest.mark.req("REQ-LOCK-007")
def test_batch_routes_cannot_touch_someone_elses_locked_item(accounts, library, secret):
    ben = accounts.ben
    ben.post("/api/media/batch_trash", json={"ids": [secret]})
    assert library.row(secret)["trashed_at"] is None
    library.set(secret, trashed_at=time.time())            # even when its owner trashed it
    ben.post("/api/media/batch_restore", json={"ids": [secret]})
    assert library.row(secret)["trashed_at"] is not None
    ben.post("/api/media/batch_delete", json={"ids": [secret]})
    assert library.path("Family/secret.jpg").exists()


@pytest.mark.req("REQ-LOCK-007")
def test_other_routes_cannot_touch_it_either(accounts, library, secret):
    ben = accounts.ben
    assert ben.post("/api/media/move", json={"ids": [secret], "album": "Elsewhere"}).get_json()["moved"] == 0
    aid = ben.post("/api/user_albums", json={"name": "b", "media_ids": [secret]}).get_json()["album"]["id"]
    ben.post(f"/api/user_albums/{aid}/items", json={"ids": [secret]})
    assert library.rows("SELECT * FROM album_media WHERE media_id = ?", (secret,)) == []
    pid = ben.post("/api/persons", json={"name": "x"}).get_json()["id"]
    ben.post(f"/api/persons/{pid}/tag/{secret}")
    assert library.rows("SELECT * FROM person_media WHERE media_id = ?", (secret,)) == []
    assert ben.post("/api/media/lock", json={"ids": [secret]}).get_json()["locked"] == 0
    accounts.unlock(ben, "ben")
    assert ben.post("/api/media/unlock", json={"ids": [secret]}).get_json()["unlocked"] == 0


@pytest.mark.req("REQ-LOCK-002")
def test_it_never_shows_up_in_any_listing(accounts, library, secret):
    for c in (accounts.ben, accounts.kit, accounts.ana):
        dump = "".join(c.get(u).get_data(as_text=True) for u in (
            "/api/media?per_page=200", "/api/media?camera=iPhone 13", "/api/media?album=Family", "/api/albums",
            "/api/cameras", "/api/locations", "/api/timeline", "/api/memories", "/api/user_albums",
            "/api/media_near?lat=10&lng=20&radius_km=5", "/api/media?q=secret"))
        assert secret not in dump
    assert accounts.ben.get("/api/cameras").get_json()[0]["count"] == 1


@pytest.mark.req("REQ-LOCK-002")
def test_a_face_group_never_shows_a_locked_photo(accounts, secret):
    groups = accounts.ben.get("/api/clusters").get_json()
    assert all(g.get("rep_media_id") != secret for g in groups)
    assert accounts.ben.get("/api/clusters/1/thumb").status_code == 404
    assert accounts.ben.get("/api/clusters/1/media").get_json() == []


@pytest.mark.req("REQ-LOCK-004")
def test_unlock_window_slides_and_expires(accounts, library, secret, monkeypatch):
    ana = accounts.ana
    assert ana.post("/api/locked/unlock", json={"password": "wrong"}).status_code == 403
    accounts.unlock(ana)
    tok = ana.token
    library.execute("UPDATE sessions SET unlocked_until = ? WHERE token = ?", (time.time() + 3, tok))
    ana.get(f"/api/media/{secret}/thumb")                  # touching locked content extends
    left = library.rows("SELECT unlocked_until FROM sessions WHERE token = ?", (tok,))[0]["unlocked_until"] - time.time()
    assert left > chitra.UNLOCK_IDLE_SECONDS - 5
    library.execute("UPDATE sessions SET unlocked_until = ? WHERE token = ?", (time.time() + 3, tok))
    ana.get("/api/media")                                  # ordinary browsing does not
    left = library.rows("SELECT unlocked_until FROM sessions WHERE token = ?", (tok,))[0]["unlocked_until"] - time.time()
    assert left < 5
    library.execute("UPDATE sessions SET unlocked_until = ? WHERE token = ?", (time.time() - 1, tok))
    assert ana.get("/api/media?locked=1").status_code == 401
    accounts.unlock(ana)
    assert ana.post("/api/locked/lock").get_json() == {"ok": True}
    assert ana.get("/api/auth/state").get_json()["unlocked"] is False


@pytest.mark.req("REQ-LOCK-009")
def test_deleting_the_owner_releases_their_items(accounts, library, secret):
    ana_id = accounts.ana.get("/api/auth/state").get_json()["user"]["id"]
    accounts.ben.delete(f"/api/users/{ana_id}")
    assert secret in [i["id"] for i in accounts.kit.get("/api/media?per_page=200").get_json()["items"]]
