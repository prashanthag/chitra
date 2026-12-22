"""Junk in, never a server error out: every route, generated parameters and
bodies (Hypothesis). A 500 means an input the code did not expect."""
import re

import pytest
from hypothesis import HealthCheck, given, settings, strategies as st

import app as chitra

PARAMS = ["page", "per_page", "kind", "album", "camera", "q", "favorites", "year", "month", "trashed", "archived",
          "sort", "dated", "undated", "folder", "locked", "days", "top_k", "lat", "lng", "radius_km", "w", "v", "as",
          "codecs", "size", "degrees", "media_id"]
JUNK = st.one_of(st.text(max_size=12), st.sampled_from(
    ["", "nan", "inf", "-inf", "-1", "0", "1e309", "0x10", "1.5", "\x00", "💥", "9" * 25, "None", "[]", "true"]))
BODY_KEYS = ["ids", "name", "password", "album", "folder", "media_ids", "cover_id", "into", "merge", "role",
             "degrees", "brightness", "contrast", "saturation", "sharpness", "auto_enhance", "crop", "files",
             "old", "new", "device"]
BODY_VALUES = st.one_of(st.none(), st.booleans(), st.integers(), st.floats(allow_nan=True), st.text(max_size=8),
                        st.lists(st.one_of(st.integers(), st.text(max_size=5), st.none()), max_size=5),
                        st.dictionaries(st.text(max_size=3), st.integers(), max_size=2))
BODIES = st.one_of(st.none(), st.integers(), st.text(max_size=10), st.lists(st.integers(), max_size=3),
                   st.dictionaries(st.sampled_from(BODY_KEYS), BODY_VALUES, max_size=6))
SKIP = {"/api/logout", "/api/locked/lock", "/api/users/<int:uid>", "/api/users"}   # would end the admin session


@pytest.fixture
def world(accounts, library, monkeypatch):
    library.photo("A/p.jpg", size=(60, 40))
    library.video("A/v.mp4", size="64x48")
    library.scan()
    # Background work would outlive the test; run it inline instead.
    monkeypatch.setattr(chitra, "start_background_scan", chitra.scan_once)
    monkeypatch.setattr(chitra, "organize_uploads", lambda: None)
    return {"photo": library.id("p.jpg"), "video": library.id("v.mp4")}


def url_for(rule: str, world) -> str:
    url = rule.replace("<mid>", world["photo"])
    url = re.sub(r"<int:[^>]+>", "1", url)
    url = re.sub(r"<path:[^>]+>", "manifest.json", url)
    return re.sub(r"<[^>]+>", "tok", url)


GET_RULES = sorted({r.rule for r in chitra.app.url_map.iter_rules() if "GET" in r.methods} - SKIP)
WRITE_RULES = sorted({(m, r.rule) for r in chitra.app.url_map.iter_rules() for m in r.methods & {"POST", "DELETE"}
                      if r.rule not in SKIP})


@pytest.mark.req("REQ-HTTP-002")
@pytest.mark.parametrize("rule", GET_RULES)
@settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(query=st.dictionaries(st.sampled_from(PARAMS), JUNK, max_size=4))
def test_get_routes_never_fail_on_junk_parameters(accounts, world, rule, query):
    r = accounts.ana.get(url_for(rule, world), query_string=query)
    # 503 is smart search's documented "no CLIP index yet" (REQ-SEARCH-002).
    documented = rule == "/api/search_semantic" and r.status_code == 503
    assert r.status_code < 500 or documented, (rule, query, r.status_code)


@pytest.mark.req("REQ-HTTP-002")
@pytest.mark.parametrize("method, rule", WRITE_RULES)
@settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(body=BODIES, query=st.dictionaries(st.sampled_from(PARAMS), JUNK, max_size=2))
def test_write_routes_never_fail_on_junk_bodies(accounts, world, method, rule, body, query):
    r = accounts.ana.open(url_for(rule, world), method=method, json=body, query_string=query)
    assert r.status_code < 500, (method, rule, body, query, r.status_code)


@pytest.mark.req("REQ-HTTP-002")
@pytest.mark.parametrize("method, rule", WRITE_RULES)
def test_write_routes_never_fail_on_a_body_that_is_not_json(accounts, world, method, rule):
    for data, ctype in (("{not json", "application/json"), ("a=b", "application/x-www-form-urlencoded"),
                        (b"\xff\xfe", "application/octet-stream")):
        r = accounts.ana.open(url_for(rule, world), method=method, data=data, content_type=ctype)
        assert r.status_code < 500, (method, rule, ctype, r.status_code)


@pytest.mark.req("REQ-HTTP-002")
@pytest.mark.parametrize("method, rule", WRITE_RULES)
def test_deeply_nested_json_is_refused_not_a_crash(accounts, world, method, rule):
    for body in ("[" * 10_000 + "]" * 10_000, '{"a":' * 10_000 + "1" + "}" * 10_000):
        r = accounts.ana.open(url_for(rule, world), method=method, data=body, content_type="application/json")
        assert r.status_code < 500, (method, rule, body[:5], r.status_code)


@pytest.mark.req("REQ-HTTP-002")
@pytest.mark.parametrize("page", [10 ** 6, 10 ** 12, 10 ** 20])
def test_absurd_page_numbers_answer_empty(accounts, world, page):
    r = accounts.ana.get(f"/api/media?page={page}&per_page=200")
    assert r.status_code in (200, 400) and (r.status_code == 400 or r.get_json()["items"] == [])
