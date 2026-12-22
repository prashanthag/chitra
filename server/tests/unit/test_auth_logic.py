"""Password hashing and the member permission table."""
import pytest

import app as chitra


@pytest.mark.req("REQ-AUTH-004")
def test_scrypt_hash_is_salted_and_verifies():
    a, b = chitra._hash_password("correct horse"), chitra._hash_password("correct horse")
    assert a != b                                   # random salt
    algo, salt, digest = a.split("$")
    assert algo == "scrypt" and len(bytes.fromhex(salt)) == 16 and len(bytes.fromhex(digest)) == 64
    assert chitra._check_password("correct horse", a) and chitra._check_password("correct horse", b)
    assert not chitra._check_password("correct hors", a)
    assert not chitra._check_password("", a)
    assert chitra._check_password("pässwörd 🔑", chitra._hash_password("pässwörd 🔑"))


@pytest.mark.req("REQ-AUTH-004")
@pytest.mark.parametrize("stored", ["", "plain", "scrypt$zz$zz", "scrypt$00$", "a$b$c$d", None])
def test_malformed_stored_hash_never_matches(stored):
    assert chitra._check_password("anything", stored) is False


MEMBER_BLOCKED = [
    ("DELETE", "/api/user_albums/3"), ("DELETE", "/api/user_albums/3/items"), ("DELETE", "/api/media/abc/share"),
    ("DELETE", "/api/persons/1/tag/abc"), ("DELETE", "/api/users/2"),
    ("POST", "/api/media/batch_trash"), ("POST", "/api/media/batch_delete"), ("POST", "/api/media/batch_restore"),
    ("POST", "/api/media/move"), ("POST", "/api/uploads/organize"), ("POST", "/api/rescan"),
    ("POST", "/api/media/0123456789abcdef/trash"), ("POST", "/api/media/0123456789abcdef/restore"),
    ("POST", "/api/media/0123456789abcdef/edit"), ("POST", "/api/media/0123456789abcdef/rotate"),
    ("PUT", "/api/media/0123456789abcdef/rotate"),
]
MEMBER_ALLOWED = [
    ("GET", "/api/media"), ("HEAD", "/api/media"), ("OPTIONS", "/api/media/batch_delete"),
    ("GET", "/api/media?trashed=1"), ("POST", "/api/upload"), ("POST", "/api/upload/check"),
    ("POST", "/api/media/0123456789abcdef/favorite"), ("POST", "/api/media/0123456789abcdef/archive"),
    ("POST", "/api/media/0123456789abcdef/share"), ("POST", "/api/user_albums"), ("POST", "/api/user_albums/3/items"),
    ("POST", "/api/user_albums/3"), ("POST", "/api/clusters/1/name"), ("POST", "/api/clusters/1/merge"),
    ("POST", "/api/persons"), ("POST", "/api/persons/1/tag/abc"), ("POST", "/api/users/me/password"),
    ("POST", "/api/logout"), ("GET", "/api/uploads/organize"),
]


@pytest.mark.req("REQ-AUTH-008")
@pytest.mark.parametrize("method, path", MEMBER_BLOCKED)
def test_member_blocked(method, path):
    assert chitra._member_blocked(path.split("?")[0], method) is True


@pytest.mark.req("REQ-AUTH-008")
@pytest.mark.parametrize("method, path", MEMBER_ALLOWED)
def test_member_allowed(method, path):
    assert chitra._member_blocked(path.split("?")[0], method) is False
