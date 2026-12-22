"""Every route, every role: who may call what. Walks Flask's URL map, so a
route added later without the right gate fails here automatically."""
import re

import pytest

import app as chitra

OPEN_EXACT = {"/", "/api/health", "/api/login", "/api/auth/state", "/api/logout", "/favicon.ico"}
OPEN_PREFIX = ("/s/", "/static/")


def concrete(rule: str) -> str:
    """A callable URL for a rule: ids that exist nowhere."""
    url = re.sub(r"<int:[^>]+>", "999", rule)
    url = re.sub(r"<path:[^>]+>", "nope.txt", url)
    url = re.sub(r"<mid>", "0123456789abcdef", url)
    return re.sub(r"<[^>]+>", "nope", url)


def routes():
    out = []
    for rule in chitra.app.url_map.iter_rules():
        for m in sorted(rule.methods - {"HEAD", "OPTIONS"}):
            out.append((m, rule.rule))
    return sorted(set(out))


ALL = routes()


@pytest.mark.req("REQ-AUTH-002")
@pytest.mark.parametrize("method, rule", ALL)
def test_signed_out_callers_get_401_on_every_private_route(accounts, method, rule):
    url = concrete(rule)
    r = accounts.anon.open(url, method=method, json={})
    if rule in OPEN_EXACT or rule.startswith(OPEN_PREFIX):
        # A public route may still answer 401 for its own reasons (a wrong
        # password at /api/login), but never "login required".
        assert r.get_json(silent=True) != {"ok": False, "error": "login required"}, (method, url)
    else:
        assert r.status_code == 401, (method, url, r.status_code)
        assert r.get_json() == {"ok": False, "error": "login required"}


@pytest.mark.req("REQ-AUTH-002")
def test_every_api_route_is_covered_by_the_matrix():
    assert len(ALL) > 70                       # the URL map was actually read


ADMIN_ONLY = [("GET", "/api/users"), ("POST", "/api/users"), ("DELETE", "/api/users/2"),
              ("POST", "/api/locked/unlock"), ("POST", "/api/media/lock"), ("POST", "/api/albums/lock"),
              ("POST", "/api/user_albums/1/lock"), ("GET", "/api/media?trashed=1")]


@pytest.mark.req("REQ-AUTH-005", "REQ-AUTH-008", "REQ-LOCK-001", "REQ-TRASH-005")
@pytest.mark.parametrize("method, url", ADMIN_ONLY)
def test_members_cannot_use_admin_routes(accounts, library, method, url):
    accounts.ana.post("/api/user_albums", json={"name": "a"})
    body = {"ids": [], "name": "x", "password": "kit-pass", "album": "A"}
    assert accounts.kit.open(url, method=method, json=body).status_code == 403


@pytest.mark.req("REQ-AUTH-008")
@pytest.mark.parametrize("method, url", [
    ("POST", "/api/media/0123456789abcdef/trash"), ("POST", "/api/media/0123456789abcdef/restore"),
    ("POST", "/api/media/0123456789abcdef/edit"), ("POST", "/api/media/0123456789abcdef/rotate"),
    ("POST", "/api/media/batch_trash"), ("POST", "/api/media/batch_restore"), ("POST", "/api/media/batch_delete"),
    ("POST", "/api/media/move"), ("POST", "/api/uploads/organize"), ("POST", "/api/rescan"),
    ("DELETE", "/api/user_albums/1"), ("DELETE", "/api/user_albums/1/items"), ("DELETE", "/api/media/0123456789abcdef/share"),
    ("DELETE", "/api/persons/1/tag/0123456789abcdef"), ("DELETE", "/api/user_albums/1/share"),
])
def test_member_writes_that_delete_or_rewrite_are_refused(accounts, method, url):
    r = accounts.kit.open(url, method=method, json={"ids": [], "album": "x"})
    assert r.status_code == 403
    assert r.get_json() == {"ok": False, "error": "members cannot delete or change files: ask an admin"}


@pytest.mark.req("REQ-AUTH-008")
def test_members_may_add_and_organise(accounts, library):
    library.photo("A/a.jpg")
    library.scan()
    a = library.id("a.jpg")
    kit = accounts.kit
    assert kit.post(f"/api/media/{a}/favorite").status_code == 200
    assert kit.post(f"/api/media/{a}/share").status_code == 200
    aid = kit.post("/api/user_albums", json={"name": "k", "media_ids": [a]}).get_json()["album"]["id"]
    assert kit.post(f"/api/user_albums/{aid}", json={"name": "k2"}).status_code == 200
    assert kit.post("/api/persons", json={"name": "p"}).status_code == 200
    assert kit.post("/api/upload/check", json={"files": []}).status_code == 200
    assert kit.get("/api/auth/state").get_json()["can_delete"] is False
    assert accounts.ana.get("/api/auth/state").get_json()["can_delete"] is True


@pytest.mark.req("REQ-AUTH-001")
def test_first_account_is_admin_whatever_is_asked_and_only_once(library):
    c = chitra.app.test_client()
    assert c.post("/api/users", json={"name": "first", "password": "pw12", "role": "member"}).get_json()["user"]["role"] == "admin"
    assert c.post("/api/users", json={"name": "second", "password": "pw12", "role": "admin"}).status_code == 401


@pytest.mark.req("REQ-AUTH-005")
def test_account_management_rules(accounts):
    ana = accounts.ana
    for body, status in (({"name": "", "password": "abcd"}, 400), ({"name": "x", "password": "abc"}, 400),
                         ({"name": "kit", "password": "abcd"}, 409), ({"name": "  ", "password": "abcd"}, 400)):
        assert ana.post("/api/users", json=body).status_code == status, body
    me = ana.get("/api/auth/state").get_json()["user"]["id"]
    assert ana.delete(f"/api/users/{me}").status_code == 400
    assert ana.delete("/api/users/999").status_code == 404
    ben_id = [u for u in ana.get("/api/users").get_json() if u["name"] == "ben"][0]["id"]
    assert ana.delete(f"/api/users/{ben_id}").status_code == 200
    assert accounts.ben.get("/api/media").status_code == 401            # sessions ended


@pytest.mark.req("REQ-AUTH-006")
def test_change_password(accounts):
    kit = accounts.kit
    assert kit.post("/api/users/me/password", json={"old": "wrong", "new": "abcd"}).status_code == 403
    assert kit.post("/api/users/me/password", json={"old": "kit-pass", "new": "abc"}).status_code == 400
    assert kit.post("/api/users/me/password", json={"old": "kit-pass", "new": "newpass"}).status_code == 200
    assert chitra.app.test_client().post("/api/login", json={"name": "kit", "password": "kit-pass"}).status_code == 401
    assert chitra.app.test_client().post("/api/login", json={"name": "kit", "password": "newpass"}).status_code == 200


@pytest.mark.req("REQ-AUTH-003")
def test_wrong_name_and_wrong_password_look_the_same(accounts):
    c = chitra.app.test_client()
    a = c.post("/api/login", json={"name": "nobody", "password": "x"})
    b = c.post("/api/login", json={"name": "ana", "password": "x"})
    assert (a.status_code, a.get_json()) == (b.status_code, b.get_json()) == (401, {"ok": False, "error": "wrong name or password"})
    for body in ({}, {"name": None, "password": None}, {"name": 5, "password": 5}):
        assert c.post("/api/login", json=body).status_code == 401
    assert c.post("/api/login", data="junk", content_type="text/plain").status_code == 401
