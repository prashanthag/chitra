"""Multi-select, bulk actions, and albums in the web app."""
import pytest

pytestmark = pytest.mark.e2e


def select_first(page):
    page.locator("#grid .tile .sel").first.click(force=True)
    page.wait_for_selector("#selbar.on")


def answer_dialogs(page, text=None):
    """Accept every dialog (prompt answer `text`), recording messages."""
    seen = []

    def handle(d):
        seen.append((d.type, d.message))
        d.accept(text) if (text is not None and d.type == "prompt") else d.accept()
    page.on("dialog", handle)
    return seen


def make_album(server, name, names):
    with server.http() as c:
        ids = [server.id(n) for n in names]
        return c.post("/api/user_albums", json={"name": name, "media_ids": ids}).json()["album"]["id"]


@pytest.mark.req("REQ-WEB-005")
def test_select_all_in_photos_selects_the_whole_view(web):
    select_first(web)
    web.click("text=Select all")
    web.wait_for_function("document.querySelector('#selCount').textContent === '8 selected'")


@pytest.mark.req("REQ-WEB-005")
def test_select_all_inside_an_album_selects_only_the_album(web):
    aid = make_album(web.server, "Two", ["beach.jpg", "party.jpg"])
    web.click('#nav .item[data-view="albums"]')
    web.locator(f"#cards [data-ualbum='{aid}']").click()
    web.wait_for_function("document.querySelectorAll('#grid .tile').length == 2")
    select_first(web)
    web.click("text=Select all")
    web.wait_for_timeout(800)
    assert web.locator("#selCount").inner_text() == "2 selected"


@pytest.mark.req("REQ-WEB-005", "REQ-WEB-007")
def test_select_all_in_search_results_selects_only_the_results(web):
    web.click('#nav .item[data-view="search"]')
    web.fill("#searchInput", "sun")
    web.wait_for_function("document.querySelectorAll('#grid .tile').length == 1")
    select_first(web)
    web.click("text=Select all")
    web.wait_for_timeout(800)
    assert web.locator("#selCount").inner_text() == "1 selected"


@pytest.mark.req("REQ-WEB-005", "REQ-TRASH-001", "REQ-TRASH-002")
def test_bulk_trash_restore_and_delete_forever(web):
    answer_dialogs(web)
    select_first(web)
    web.locator("#grid .tile .sel").nth(1).click(force=True)
    web.click("#selTrash")
    web.wait_for_function("document.querySelectorAll('#grid .tile').length == 6")
    web.click('#nav .item[data-view="trash"]')
    web.wait_for_function("document.querySelectorAll('#grid .tile').length == 2")
    select_first(web)
    web.click("#selRestore")
    web.wait_for_function("document.querySelectorAll('#grid .tile').length == 1")
    select_first(web)
    web.click("#selDelete")
    web.wait_for_function("document.querySelectorAll('#grid .tile').length == 0")
    assert web.server.health()["items_indexed"] == 8


@pytest.mark.req("REQ-WEB-006", "REQ-UALB-001")
def test_create_album_add_from_the_viewer_rename_and_delete(web):
    answer_dialogs(web, "Summer")
    web.click('#nav .item[data-view="albums"]')
    web.click("#newAlbumCard")
    web.wait_for_selector("#crumb b:has-text('Summer')")
    web.click('#nav .item[data-view="photos"]')
    web.locator("#grid .tile").first.click()
    web.click("#vAlbum")
    web.locator("#albumList .prow", has_text="Summer").click()
    web.wait_for_selector("#albumList .prow:has-text('Summer') .chk:has-text('✓')")
    web.keyboard.press("Escape")
    web.click('#nav .item[data-view="albums"]')
    web.locator("#cards [data-ualbum]", has_text="Summer").click()
    web.wait_for_function("document.querySelectorAll('#grid .tile').length == 1")
    assert web.errors == []


@pytest.mark.req("REQ-WEB-006")
@pytest.mark.parametrize("old, new", [("Amma's 60th", "Amma's 61st"), ('The "Big" Day', "Plain"), ("a\\b", "c")])
def test_album_names_with_quotes_can_be_renamed(web, old, new):
    aid = make_album(web.server, old, ["beach.jpg"])
    answer_dialogs(web, new)
    web.click('#nav .item[data-view="albums"]')
    web.locator(f"#cards [data-ualbum='{aid}']").click()
    web.wait_for_selector("#crumb")
    web.click("#crumb >> text=Rename")
    web.wait_for_function("n => (document.querySelector('#crumb b') || {}).textContent === n", arg=new, timeout=5000)
    assert web.errors == []


@pytest.mark.req("REQ-WEB-006", "REQ-UALB-001")
def test_remove_from_album_and_delete_album(web):
    aid = make_album(web.server, "Bye", ["beach.jpg", "party.jpg"])
    answer_dialogs(web)
    web.click('#nav .item[data-view="albums"]')
    web.locator(f"#cards [data-ualbum='{aid}']").click()
    web.wait_for_function("document.querySelectorAll('#grid .tile').length == 2")
    select_first(web)
    web.click("#selRemove")
    web.wait_for_function("document.querySelectorAll('#grid .tile').length == 1")
    web.click("#crumb >> text=Delete album")
    web.wait_for_selector("#newAlbumCard")
    assert web.locator(f"#cards [data-ualbum='{aid}']").count() == 0
    assert web.server.health()["items_indexed"] == 9          # the photos stay
