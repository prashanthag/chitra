"""Hostile input: SQL metacharacters, path tricks, markup."""
import pytest

import app as chitra


@pytest.mark.req("REQ-SEC-003")
@pytest.mark.parametrize("value", ["' OR 1=1 --", '" OR ""="', "%' UNION SELECT * FROM users --", "\\", "\x00", "🙂'"])
@pytest.mark.parametrize("param", ["q", "album", "camera", "folder", "kind", "sort", "year", "month"])
def test_filter_values_cannot_change_the_query(client, library, param, value):
    library.photo("A/a.jpg")
    library.scan()
    r = client.get("/api/media", query_string={param: value, "year": "2024" if param == "month" else None})
    assert r.status_code == 200
    d = r.get_json()
    if param in ("q", "album", "camera", "folder"):
        assert d["total"] == 0 and d["items"] == []


@pytest.mark.req("REQ-SEC-001")
@pytest.mark.parametrize("path", ["/static/../app.py", "/static/..%2fapp.py", "/static/%2e%2e/app.py",
                                  "/static//etc/passwd", "/static/../cache/index.db"])
def test_static_route_never_leaves_the_static_folder(client, library, path):
    r = client.get(path)
    assert r.status_code in (400, 404) or b"def main" not in r.data


@pytest.mark.req("REQ-SEC-002")
def test_album_name_with_markup_is_escaped_on_the_public_page(client, library):
    library.photo("A/a.jpg")
    library.scan()
    aid = client.post("/api/user_albums", json={"name": "<img src=x onerror=alert(1)>",
                                                "media_ids": [library.id("a.jpg")]}).get_json()["album"]["id"]
    tok = client.post(f"/api/user_albums/{aid}/share").get_json()["token"]
    html = client.get(f"/s/a/{tok}").get_data(as_text=True)
    assert "<img src=x" not in html
