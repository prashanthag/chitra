"""Public share links for items (/s/<token>) and albums (/s/a/<token>)."""
import io

import pytest
from PIL import Image

import support


@pytest.mark.req("REQ-SHARE-001")
def test_mint_reuse_revoke(client, library):
    library.photo("A/a.jpg")
    library.scan()
    a = library.id("a.jpg")
    t1 = client.post(f"/api/media/{a}/share").get_json()["token"]
    assert client.post(f"/api/media/{a}/share").get_json()["token"] == t1
    assert len(t1) >= 16                                         # token_urlsafe(12): 96 bits
    assert client.get(f"/s/{t1}").status_code == 200
    assert client.delete(f"/api/media/{a}/share").get_json() == {"ok": True}
    assert client.get(f"/s/{t1}").status_code == 404
    assert client.get(f"/s/{t1}/file").status_code == 404
    t2 = client.post(f"/api/media/{a}/share").get_json()["token"]
    assert t2 != t1
    assert client.post("/api/media/0123456789abcdef/share").status_code == 404


@pytest.mark.req("REQ-SHARE-002")
def test_public_page_and_file_need_no_login(accounts, library):
    library.photo("A/a.jpg", size=(50, 40))
    library.video("A/v.mp4", size="160x120")
    library.scan()
    t = accounts.ana.post(f"/api/media/{library.id('a.jpg')}/share").get_json()["token"]
    tv = accounts.ana.post(f"/api/media/{library.id('v.mp4')}/share").get_json()["token"]
    anon = accounts.anon
    assert "<img" in anon.get(f"/s/{t}").get_data(as_text=True)
    assert anon.get(f"/s/{t}/file").data == library.path("A/a.jpg").read_bytes()
    assert "<video" in anon.get(f"/s/{tv}").get_data(as_text=True)
    r = anon.get(f"/s/{tv}/file", headers={"Range": "bytes=0-9"})
    assert r.status_code == 206 and len(r.data) == 10
    assert anon.get("/s/nope").status_code == 404 and anon.get("/s/nope/file").status_code == 404


@pytest.mark.req("REQ-SHARE-002")
def test_shared_heic_is_served_as_jpeg(client, library):
    support.heic(library.path("H/h.heic"), size=(40, 30))
    library.scan()
    t = client.post(f"/api/media/{library.id('h.heic')}/share").get_json()["token"]
    r = client.get(f"/s/{t}/file")
    assert r.mimetype == "image/jpeg" and Image.open(io.BytesIO(r.data)).size == (40, 30)


@pytest.mark.req("REQ-SHARE-002", "REQ-LOCK-001")
def test_locking_revokes_and_blocks_sharing(accounts, library):
    library.photo("A/a.jpg")
    library.scan()
    a = library.id("a.jpg")
    t = accounts.ana.post(f"/api/media/{a}/share").get_json()["token"]
    accounts.ana.post("/api/media/lock", json={"ids": [a]})
    assert accounts.anon.get(f"/s/{t}").status_code == 404
    accounts.unlock(accounts.ana)
    assert accounts.ana.post(f"/api/media/{a}/share").status_code == 403


@pytest.mark.req("REQ-SHARE-004", "REQ-SEC-002")
def test_share_page_escapes_the_file_name(client, library):
    evil = 'x"><img src=x onerror=alert(1)>.jpg'       # a file name cannot hold "/"
    library.photo(f"A/{evil}")
    library.scan()
    t = client.post(f"/api/media/{library.id(evil)}/share").get_json()["token"]
    html = client.get(f"/s/{t}").get_data(as_text=True)
    assert "<img src=x" not in html and "&lt;img src=x onerror=alert(1)&gt;" in html


@pytest.mark.req("REQ-SHARE-003", "REQ-SHARE-004")
def test_album_page_lists_only_live_members_and_escapes(client, library):
    for n in ("a", "b", "c", "outside"):
        library.photo(f"A/{n}.jpg")
    library.video("A/v.mp4")
    library.scan()
    ids = {n: library.id(f"{n}.jpg") for n in ("a", "b", "c", "outside")}
    alb = client.post("/api/user_albums", json={"name": "<b>Trip</b> & co",
                                                "media_ids": [ids["a"], ids["b"], ids["c"], library.id("v.mp4")]}).get_json()["album"]
    client.post(f"/api/media/{ids['b']}/trash")
    library.set(ids["c"], private_to=1)
    r = client.post(f"/api/user_albums/{alb['id']}/share").get_json()
    assert r["url"] == f"/s/a/{r['token']}"
    html = client.get(r["url"]).get_data(as_text=True)
    assert "&lt;b&gt;Trip&lt;/b&gt; &amp; co" in html and "<b>Trip" not in html
    assert "2 items" in html and ids["a"] in html and ids["b"] not in html and ids["c"] not in html
    tok = r["token"]
    assert client.get(f"/s/a/{tok}/thumb/{ids['a']}").status_code == 200
    assert client.get(f"/s/a/{tok}/file/{ids['a']}").data == library.path("A/a.jpg").read_bytes()
    for other in (ids["outside"], ids["b"], ids["c"]):
        assert client.get(f"/s/a/{tok}/file/{other}").status_code == 404
        assert client.get(f"/s/a/{tok}/thumb/{other}").status_code == 404
    client.delete(f"/api/user_albums/{alb['id']}/share")
    assert client.get(r["url"]).status_code == 404


@pytest.mark.req("REQ-SHARE-005")
def test_a_locked_album_cannot_be_shared(accounts, library):
    library.photo("A/a.jpg")
    library.scan()
    aid = accounts.ana.post("/api/user_albums", json={"name": "p", "media_ids": [library.id("a.jpg")]}).get_json()["album"]["id"]
    accounts.ana.post(f"/api/user_albums/{aid}/lock")
    assert accounts.ana.post(f"/api/user_albums/{aid}/share").status_code == 403
