"""axe-core over every main view of the web app (serious and critical)."""
import pytest
from axe_playwright_python.sync_playwright import Axe

pytestmark = pytest.mark.a11y
SERIOUS = ("serious", "critical")


def serious(page):
    res = Axe().run(page).response
    return sorted({(v["id"], v["impact"]) for v in res["violations"] if v["impact"] in SERIOUS})


def goto_view(page, view):
    page.click(f'#nav .item[data-view="{view}"]')
    page.wait_for_timeout(600)


@pytest.mark.req("REQ-WEB-013")
@pytest.mark.parametrize("view", ["albums", "cameras", "videos", "favorites", "search", "trash"])
def test_views(web, view):
    goto_view(web, view)
    assert serious(web) == []


@pytest.mark.req("REQ-WEB-013")
def test_viewer(web):
    web.locator("#grid .tile").first.click()
    web.wait_for_selector("#viewer.on")
    assert serious(web) == []


@pytest.mark.req("REQ-WEB-013")
def test_dialogs(web):
    web.click("#navAccount")
    web.wait_for_selector("#accountpop.on")
    assert serious(web) == []


@pytest.mark.req("REQ-WEB-013")
def test_photo_grid_is_usable_from_the_keyboard(web):
    """A keyboard user can reach a photo and open it."""
    for _ in range(30):
        web.keyboard.press("Tab")
        if web.evaluate("document.activeElement && document.activeElement.classList.contains('tile')"):
            break
    assert web.evaluate("document.activeElement.classList.contains('tile')")
    web.keyboard.press("Enter")
    web.wait_for_selector("#viewer.on", timeout=3000)
