"""Sign-in, roles and the Locked folder in the web app."""
import pytest

import support

pytestmark = pytest.mark.e2e


def api(server, token=None):
    return server.http(token)


def bootstrap(server):
    with api(server) as c:
        c.post("/api/users", json={"name": "ana", "password": "ana-pass"})
        tok = c.post("/api/login", json={"name": "ana", "password": "ana-pass"}).json()["token"]
    with api(server, tok) as c:
        c.post("/api/users", json={"name": "kit", "password": "kit-pass", "role": "member"})
    return tok


def sign_in(page, server, name, pw):
    page.goto(server.url)
    page.wait_for_selector("#loginpop.on")
    page.fill("#loginName", name)
    page.fill("#loginPw", pw)
    page.click("#loginpop button.accent")


@pytest.mark.req("REQ-WEB-009")
def test_first_run_creates_the_admin_then_asks_to_sign_in(server, page):
    page.goto(server.url)
    page.wait_for_selector("#grid .tile")
    page.click("#navAccount")
    page.fill("#nuName", "ana")
    page.fill("#nuPw", "ana-pass")
    page.click("text=Create admin")
    page.wait_for_selector("#loginpop.on")
    page.fill("#loginName", "ana")
    page.fill("#loginPw", "wrong")
    page.click("#loginpop button.accent")
    page.wait_for_selector("#loginErr:has-text('Wrong name or password')")
    page.fill("#loginPw", "ana-pass")
    page.click("#loginpop button.accent")
    page.wait_for_selector("#loginpop:not(.on)", state="attached")
    page.wait_for_selector("#grid .tile")
    assert page.locator("#accountLabel").inner_text() == "ana"


@pytest.mark.req("REQ-WEB-009", "REQ-AUTH-008")
def test_a_member_sees_no_delete_controls_trash_or_locked(server, page):
    bootstrap(server)
    sign_in(page, server, "kit", "kit-pass")
    page.wait_for_selector("#grid .tile")
    assert page.locator('#nav .item[data-view="trash"]').is_hidden()
    assert page.locator('#nav .item[data-view="locked"]').is_hidden()
    page.locator("#grid .tile").first.click()
    assert page.locator("#vTrash").is_hidden() and page.locator("#vMove").is_hidden() and page.locator("#vLock").is_hidden()
    assert page.locator("#vFav").is_visible() and page.locator("#vAlbum").is_visible()


@pytest.mark.req("REQ-WEB-009", "REQ-AUTH-005")
def test_admin_manages_users_including_names_with_quotes(server, page):
    tok = bootstrap(server)
    with api(server, tok) as c:
        c.post("/api/users", json={"name": "O'Brien", "password": "pass1"})
    sign_in(page, server, "ana", "ana-pass")
    page.wait_for_selector("#grid .tile")
    page.on("dialog", lambda d: d.accept())
    page.click("#navAccount")
    row = page.locator("#accountBody .urow", has_text="O'Brien")
    row.locator(".del").click()
    page.wait_for_function("!document.querySelector('#accountBody').textContent.includes(\"O'Brien\")", timeout=5000)
    with api(server, tok) as c:
        assert "O'Brien" not in [u["name"] for u in c.get("/api/users").json()]


@pytest.mark.req("REQ-WEB-010", "REQ-LOCK-004")
def test_locked_folder_asks_every_time_and_relocks_after_a_minute_idle(server, page):
    tok = bootstrap(server)
    with api(server, tok) as c:
        c.post("/api/media/lock", json={"ids": [server.id("beach.jpg")]})
    page.clock.install()
    sign_in(page, server, "ana", "ana-pass")
    page.wait_for_selector("#grid .tile")
    assert page.locator("#grid .tile").count() == 7
    page.click('#nav .item[data-view="locked"]')
    page.wait_for_selector("#pwpop.on")
    page.fill("#pwInput", "nope")
    page.click("#pwOk")
    page.wait_for_selector("#pwErr:has-text('Wrong password')")
    page.fill("#pwInput", "ana-pass")
    page.click("#pwOk")
    page.wait_for_selector("#grid .tile")
    assert page.locator("#grid .tile").count() == 1
    page.clock.fast_forward("01:05")
    page.wait_for_selector('#nav .item.active[data-view="photos"]')
    assert page.request.get(server.url + "/api/auth/state").json()["unlocked"] is False
    page.click('#nav .item[data-view="locked"]')
    page.wait_for_selector("#pwpop.on")                   # asks again


@pytest.mark.req("REQ-WEB-010", "REQ-LOCK-004")
@pytest.mark.parametrize("leave", ["idle", "back"])
def test_the_editor_does_not_keep_a_locked_photo_on_screen(server, page, leave):
    tok = bootstrap(server)
    with api(server, tok) as c:
        c.post("/api/media/lock", json={"ids": [server.id("beach.jpg")]})
    page.clock.install()
    sign_in(page, server, "ana", "ana-pass")
    page.wait_for_selector("#grid .tile")
    page.click('#nav .item[data-view="locked"]')
    page.fill("#pwInput", "ana-pass")
    page.click("#pwOk")
    page.wait_for_function("document.querySelectorAll('#grid .tile').length === 1")
    page.click("#grid .tile")
    page.wait_for_selector("#viewer.on")
    page.evaluate("openEditor()")
    page.wait_for_selector("#editor.on")
    if leave == "idle":
        page.clock.fast_forward("01:05")
        page.wait_for_selector('#nav .item.active[data-view="photos"]')
    else:
        page.go_back()
    page.wait_for_selector("#editor", state="hidden")
    assert not page.get_attribute("#edImg", "src")


@pytest.mark.req("REQ-WEB-010")
def test_locked_folder_pages_through_everything(live, page):
    def seed(media):
        for i in range(95):
            support.jpeg(media / f"Bulk/{i:03d}.jpg", size=(16, 16), color=(i * 2, 50, 100),
                         taken=f"2021:02:{1 + i % 27:02d} 10:{i % 60:02d}:00")
    srv = live(seed=seed)
    tok = bootstrap(srv)
    with api(srv, tok) as c:
        c.post("/api/albums/lock", json={"album": "Bulk"})
    sign_in(page, srv, "ana", "ana-pass")
    page.wait_for_selector("#grid .tile, #status:has-text('Nothing here')")
    page.click('#nav .item[data-view="locked"]')
    page.fill("#pwInput", "ana-pass")
    page.click("#pwOk")
    page.wait_for_selector("#grid .tile")
    for _ in range(10):
        page.locator("#main").evaluate("m => m.scrollTo(0, m.scrollHeight)")
        page.wait_for_timeout(200)
    assert page.locator("#grid .tile").count() == 95


@pytest.mark.req("REQ-WEB-009")
def test_signing_out_returns_to_the_sign_in_box(server, page):
    bootstrap(server)
    sign_in(page, server, "ana", "ana-pass")
    page.wait_for_selector("#grid .tile")
    page.click("#navAccount")
    with page.expect_navigation():
        page.click("#accountBody >> text=sign out")
    page.wait_for_selector("#loginpop.on")
