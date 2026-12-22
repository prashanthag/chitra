"""Sessions that end, and items that vanish, while a tab is open (found by
exploratory testing with two tabs and two accounts)."""
import pytest

pytestmark = pytest.mark.e2e


def accounts(server):
    """ana (admin) and kit (member); returns an admin token for set-up calls."""
    with server.http() as c:
        c.post("/api/users", json={"name": "ana", "password": "ana-pass"}).raise_for_status()
        tok = c.post("/api/login", json={"name": "ana", "password": "ana-pass"}).json()["token"]
    with server.http(tok) as c:
        c.post("/api/users", json={"name": "kit", "password": "kit-pass", "role": "member"}).raise_for_status()
    return tok


def open_signed_in(page, server, name, pw):
    with server.http() as c:
        tok = c.post("/api/login", json={"name": name, "password": pw}).json()["token"]
    page.context.add_cookies([{"name": "chitra_session", "value": tok, "url": server.url}])
    page.goto(server.url)
    page.wait_for_selector("#grid .tile")
    page.page_errors = []
    page.on("pageerror", lambda e: page.page_errors.append(str(e)))
    return tok


def prompts(page):
    return page.evaluate("""() => ({
        signIn: document.querySelector('#loginpop').classList.contains('on'),
        lockedPassword: document.querySelector('#pwpop').classList.contains('on')})""")


@pytest.mark.req("REQ-WEB-009", "REQ-AUTH-010")
def test_a_session_ended_elsewhere_asks_to_sign_in_again(server, page):
    admin = accounts(server)
    open_signed_in(page, server, "ana", "ana-pass")
    with server.http(admin) as c:                 # the password changed on another device
        c.post("/api/users/me/password", json={"old": "ana-pass", "new": "ana-new"}).raise_for_status()
    page.click('#nav .item[data-view="favorites"]')
    page.wait_for_selector("#loginpop.on, #pwpop.on")
    assert prompts(page) == {"signIn": True, "lockedPassword": False}


@pytest.mark.req("REQ-WEB-009", "REQ-AUTH-006")
def test_a_deleted_member_is_asked_to_sign_in(server, page):
    admin = accounts(server)
    open_signed_in(page, server, "kit", "kit-pass")
    with server.http(admin) as c:
        kit = [u["id"] for u in c.get("/api/users").json() if u["name"] == "kit"][0]
        c.delete(f"/api/users/{kit}").raise_for_status()
    page.click('#nav .item[data-view="videos"]')
    page.wait_for_selector("#loginpop.on, #pwpop.on")
    assert prompts(page) == {"signIn": True, "lockedPassword": False}


@pytest.mark.req("REQ-WEB-015", "REQ-LOCK-002")
def test_acting_on_an_item_that_just_went_says_so(server, page):
    admin = accounts(server)
    open_signed_in(page, server, "kit", "kit-pass")
    page.locator("#grid .tile", has=page.locator('img[alt="beach.jpg"]')).first.click()
    page.wait_for_selector("#viewer.on")
    with server.http(admin) as c:                 # the owner locks it meanwhile
        c.post("/api/media/lock", json={"ids": [server.id("beach.jpg")]}).raise_for_status()
    page.click("#vFav")
    page.wait_for_selector("#toast.on")
    assert "no longer available" in page.locator("#toast").inner_text()
    page.wait_for_selector("#viewer:not(.on)", state="attached")
    page.wait_for_timeout(500)
    assert "beach.jpg" not in page.locator("#grid .tile img").evaluate_all("els => els.map(e => e.alt)")
    assert page.page_errors == []
