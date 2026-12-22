"""Session tokens and cookies."""
import io
import re
import sys

import pytest

import app as chitra


@pytest.mark.req("REQ-AUTH-003")
def test_token_is_long_and_random(accounts):
    t1 = accounts.login("ana").token
    t2 = accounts.login("ana").token
    assert t1 != t2 and len(t1) >= 43 and re.fullmatch(r"[A-Za-z0-9_\-]+", t1)


@pytest.mark.req("REQ-AUTH-003")
def test_session_cookie_flags(accounts):
    r = chitra.app.test_client().post("/api/login", json={"name": "ana", "password": "ana-pass"})
    cookie = r.headers["Set-Cookie"]
    assert "chitra_session=" in cookie and "SameSite=Lax" in cookie and "Path=/" in cookie
    assert "HttpOnly" in cookie


@pytest.mark.req("REQ-AUTH-002")
def test_bearer_and_cookie_both_work_and_garbage_does_not(accounts):
    tok = accounts.ana.token
    c = chitra.app.test_client()
    assert c.get("/api/media", headers={"Authorization": f"Bearer {tok}"}).status_code == 200
    assert c.get("/api/media", headers={"Authorization": f"bearer   {tok}  "}).status_code == 200
    for bad in ("Bearer ", "Bearer nope", "Basic abc", tok):
        assert chitra.app.test_client().get("/api/media", headers={"Authorization": bad}).status_code == 401, bad
    c2 = chitra.app.test_client()
    c2.set_cookie("chitra_session", "forged")
    assert c2.get("/api/media").status_code == 401


@pytest.mark.req("REQ-AUTH-009")
def test_tokens_in_the_url_are_not_accepted(accounts):
    tok = accounts.ana.token
    assert chitra.app.test_client().get(f"/api/media?session={tok}").status_code == 401


@pytest.mark.req("REQ-AUTH-009")
def test_request_log_never_contains_a_token(accounts, library, monkeypatch, capsys):
    monkeypatch.setattr(chitra, "LOG_REQUESTS", True)
    tok = accounts.ana.token
    c = chitra.app.test_client()
    c.get(f"/api/media?session={tok}")
    c.get("/api/media", headers={"Authorization": f"Bearer {tok}"})
    c.post("/api/login", json={"name": "ana", "password": "ana-pass"})
    out = capsys.readouterr().out
    assert "[req]" in out and tok not in out and "ana-pass" not in out


@pytest.mark.req("REQ-AUTH-007")
def test_logout_ends_the_session_everywhere_it_was_used(accounts):
    tok = accounts.kit.token
    r = accounts.kit.post("/api/logout")
    assert r.get_json() == {"ok": True} and "chitra_session=;" in r.headers["Set-Cookie"]
    assert chitra.app.test_client().get("/api/media", headers={"Authorization": f"Bearer {tok}"}).status_code == 401
    assert chitra.app.test_client().post("/api/logout").get_json() == {"ok": True}      # harmless when signed out


@pytest.mark.req("REQ-AUTH-010")
def test_password_change_ends_other_sessions(accounts):
    phone = accounts.login("kit")
    accounts.kit.post("/api/users/me/password", json={"old": "kit-pass", "new": "kit-pass-2"})
    assert phone.get("/api/media").status_code == 401
    assert accounts.kit.get("/api/media").status_code == 200        # the session that changed it stays


@pytest.mark.req("REQ-AUTH-003")
def test_last_seen_is_refreshed_lazily(accounts, library):
    tok = accounts.ana.token
    library.execute("UPDATE sessions SET last_seen = 1 WHERE token = ?", (tok,))
    accounts.ana.get("/api/media")
    assert library.rows("SELECT last_seen FROM sessions WHERE token = ?", (tok,))[0]["last_seen"] > 1000
