"""Once an account exists the API needs a session."""
import pytest


@pytest.mark.req("REQ-AUTH-002")
def test_api_requires_login_once_accounts_exist(accounts):
    r = accounts.anon.get("/api/media")
    assert r.status_code == 401
    assert r.get_json() == {"ok": False, "error": "login required"}
    assert accounts.anon.get("/api/health").status_code == 200
    assert accounts.kit.get("/api/media").status_code == 200
