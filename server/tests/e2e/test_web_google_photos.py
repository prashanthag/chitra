"""The Google Photos panel of the web app. Google itself is not reachable
from a test: its side is played by canned status answers; the Takeout
import is real, through the browser, from archive to grid."""
import io
import json
import zipfile

import pytest

import support

pytestmark = pytest.mark.e2e

STATUS = {"ok": True, "configured": True, "connected": True, "admin": True, "can_send": True, "can_pick": True,
          "export": {"pending": 0, "done": 0, "failed": 0, "skipped": 0, "failures": [], "state": "idle", "error": None},
          "pick": None, "takeout": {"archives": [], "job": None, "folder": "/x/.google-takeout"}}


def fake(page, path, answer, status=200):
    calls = []

    def handle(route):
        calls.append(route.request.post_data_json if route.request.post_data else None)
        body = answer(calls[-1]) if callable(answer) else answer
        route.fulfill(status=status, content_type="application/json", body=json.dumps(body))
    page.route(f"**/api/google/{path}", handle)
    return calls


@pytest.mark.req("REQ-GOOGLE-015", "REQ-GOOGLE-014", "REQ-GOOGLE-011")
def test_a_takeout_archive_goes_from_the_browser_into_the_library(web):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Takeout/Google Photos/Photos from 2017/gift.jpg", support.jpeg_bytes(color=(9, 99, 9)))
        z.writestr("Takeout/Google Photos/Photos from 2017/gift.jpg.json",
                   json.dumps({"photoTakenTime": {"timestamp": "1500000000"}}))
    web.click("#navGoogle")
    web.wait_for_selector("#gTakeoutBody button:has-text('Add archives')")
    assert web.locator("#gTakeoutBody button:has-text('Import')").is_disabled()
    web.set_input_files("#gFiles", [{"name": "takeout-1.zip", "mimeType": "application/zip", "buffer": buf.getvalue()}])
    web.wait_for_selector("#gTakeoutBody :text('✓ takeout-1.zip')")
    web.click("#gTakeoutBody button:has-text('Import')")
    web.wait_for_selector("#gTakeoutBody :text('1 added')")
    with web.server.http() as c:
        assert "gift.jpg" in [i["name"] for i in c.get("/api/media").json()["items"]]
    assert web.errors == []


@pytest.mark.req("REQ-GOOGLE-015", "REQ-GOOGLE-005")
def test_sending_says_how_much_before_it_starts(web):
    fake(web, "status", STATUS)
    calls = fake(web, "export", {"ok": True, "queued": 2, "bytes": 3_400_000, "already_sent": 1, "unsupported": 0, "unavailable": 0})
    said = []
    web.on("dialog", lambda d: (said.append(d.message), d.dismiss() if len(said) == 1 else d.accept()))
    for i in range(3):
        web.locator("#grid .tile .sel").nth(i).click(force=True)
    web.click("#selGoogle")
    web.wait_for_timeout(300)
    assert "Send 2 items (3.4 MB)" in said[0] and "1 already sent" in said[0] and "storage" in said[0]
    assert [c.get("dry_run") for c in calls] == [True]              # said no: nothing is sent
    web.click("#selGoogle")
    web.wait_for_selector("#googlepop.on")
    assert len(calls) == 3 and not calls[2].get("dry_run") and len(calls[2]["ids"]) == 3


@pytest.mark.req("REQ-GOOGLE-015", "REQ-GOOGLE-001")
def test_unconnected_leads_to_setup_and_typing_survives_the_refresh(web):
    web.locator("#grid .tile .sel").first.click(force=True)
    web.click("#selGoogle")
    web.wait_for_selector("#gConnect :text('One-time setup')")
    web.fill("#gId", "half typed")
    web.wait_for_timeout(2600)
    assert web.input_value("#gId") == "half typed"
    web.fill("#gId", "1-a.apps.googleusercontent.com")
    web.fill("#gSecret", "s")
    web.click("#gConnect button:has-text('Save')")
    web.wait_for_selector("#gConnect button:has-text('Connect Google Photos')")


@pytest.mark.req("REQ-GOOGLE-015", "REQ-SEC-002")
def test_names_from_google_are_shown_as_text(web):
    evil = "<img src=x onerror=window.pwned=1>"
    s = json.loads(json.dumps(STATUS))
    s["export"].update(failed=1, failures=[{"name": evil, "error": evil}])
    s["pick"] = {"state": "error", "error": evil, "added": 1, "failed": 1, "errors": [evil], "unsupported": {evil: 1}}
    s["takeout"].update(archives=[{"name": evil, "size": 5, "complete": True}], job={**s["pick"], "current": evil}, folder=evil)
    fake(web, "status", s)
    web.click("#navGoogle")
    web.wait_for_selector("#gPickBody :text('1 added')")
    assert web.locator("#googlepop img").count() == 0 and web.evaluate("window.pwned") is None


@pytest.mark.req("REQ-GOOGLE-015")
@pytest.mark.parametrize("word, text", [("connected", "is connected"), ("denied", "permission was not given"), ("nonsense", "could not")])
def test_coming_back_from_google(web, word, text):
    web.goto(web.server.url + "/?google=" + word)
    web.wait_for_selector(f"#toast.on:has-text('{text}')")
    assert web.url.endswith("/") and web.locator("#googlepop.on").count() == 1


@pytest.mark.a11y
@pytest.mark.req("REQ-GOOGLE-015", "REQ-WEB-013")
def test_the_panel_is_accessible(web):
    from axe_playwright_python.sync_playwright import Axe
    web.click("#navGoogle")
    web.wait_for_selector("#gTakeoutBody button")
    bad = [(v["id"], v["impact"]) for v in Axe().run(web).response["violations"] if v["impact"] in ("serious", "critical")]
    assert bad == []
