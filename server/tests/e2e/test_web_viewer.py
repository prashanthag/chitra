"""The full-screen viewer."""
import pytest

import support

pytestmark = pytest.mark.e2e


def open_first(page):
    page.locator("#grid .tile").first.click()
    page.wait_for_selector("#viewer.on")


@pytest.mark.req("REQ-WEB-003")
def test_open_step_and_close_with_keys_and_back(web):
    open_first(web)
    first = web.locator("#stage img, #stage video").get_attribute("src")
    assert web.locator("#prev").evaluate("e => getComputedStyle(e).visibility") == "hidden"
    web.keyboard.press("ArrowRight")
    assert web.locator("#stage img, #stage video").get_attribute("src") != first
    web.keyboard.press("ArrowLeft")
    assert web.locator("#stage img, #stage video").get_attribute("src") == first
    web.keyboard.press("Escape")
    web.wait_for_selector("#viewer.on", state="detached")
    open_first(web)
    web.go_back()
    web.wait_for_selector("#viewer.on", state="detached")
    assert web.locator("#grid .tile").count() == 8


@pytest.mark.req("REQ-WEB-003")
def test_photos_use_the_preview_and_videos_play_through_play(web):
    open_first(web)
    srcs = []
    for _ in range(8):
        el = web.locator("#stage img, #stage video")
        srcs.append(el.get_attribute("src"))
        web.keyboard.press("ArrowRight")
    assert any("/preview?v=" in s for s in srcs)
    vids = [s for s in srcs if "/play?codecs=" in s]
    assert vids and all("h264" in s for s in vids)


@pytest.mark.req("REQ-WEB-004")
def test_info_panel(web):
    web.locator("#grid .tile").first.click()
    web.click("#vInfo")
    web.wait_for_selector("#infopop.on .irow")
    rows = dict(zip(web.locator("#infoRows .ik").all_inner_texts(), web.locator("#infoRows .iv").all_inner_texts()))
    assert rows["Name"] == "sunset.jpg" and rows["Camera"] == "Google Pixel 8" and rows["Folder"] == "Pixel 8"


@pytest.mark.req("REQ-WEB-004", "REQ-FAV-001")
def test_favourite_from_the_viewer_marks_the_tile(web):
    open_first(web)
    web.click("#vFav")
    web.wait_for_selector("#vFav.on")
    web.keyboard.press("Escape")
    assert web.locator("#grid .tile").first.locator(".fav").count() == 1


@pytest.mark.req("REQ-WEB-004", "REQ-TRASH-001")
def test_trash_from_the_viewer_asks_first(web):
    answer = {"accept": False}
    web.on("dialog", lambda d: d.accept() if answer["accept"] else d.dismiss())
    open_first(web)
    web.click("#vTrash")
    web.wait_for_timeout(300)
    assert web.locator("#viewer.on").count() == 1          # dismissed: nothing happened
    answer["accept"] = True
    web.click("#vTrash")
    web.wait_for_function("document.querySelectorAll('#grid .tile').length == 7")
    web.click('#nav .item[data-view="trash"]')
    web.wait_for_selector("#grid .tile")
    assert web.locator("#grid .tile").count() == 1


@pytest.mark.req("REQ-WEB-004")
def test_every_viewer_action_is_on_screen_on_a_phone(web):
    web.set_viewport_size({"width": 390, "height": 844})
    web.locator("#grid .tile").first.click()
    web.wait_for_selector("#viewer.on")
    off = web.evaluate("""() => [...document.querySelectorAll('#viewer .top button')]
        .filter(b => b.offsetParent !== null)
        .filter(b => { const r = b.getBoundingClientRect(); return r.left < 0 || r.right > innerWidth; })
        .map(b => b.id || b.textContent)""")
    assert off == []


def seed_camera_photos(media):
    """Two full-size camera photos: zooming only means something on a photo
    larger than the screen."""
    support.jpeg(media / "Camera/2024/big1.jpg", size=(3000, 2000), color=(40, 90, 160),
                 taken="2024:05:02 10:00:00")
    support.jpeg(media / "Camera/2024/big2.jpg", size=(3000, 2000), color=(160, 90, 40),
                 taken="2024:05:01 10:00:00")


@pytest.fixture
def big(live, page):
    srv = live(seed=seed_camera_photos)
    page.errors = []
    page.on("pageerror", lambda e: page.errors.append(str(e)))
    page.set_default_timeout(15_000)
    page.goto(srv.url + "/")
    page.wait_for_selector("#grid .tile")
    return page


ZOOM = "() => { const t = new DOMMatrix(getComputedStyle(document.querySelector('#stage img')).transform);" \
       " return {s: t.a, x: t.e, y: t.f}; }"


def open_photo(page):
    open_first(page)
    page.wait_for_function("document.querySelector('#stage img')?.complete")
    page.wait_for_timeout(200)          # let the transform transition settle
    return page.locator("#stage img")


def settled(page):
    page.wait_for_timeout(250)
    return page.evaluate(ZOOM)


@pytest.mark.req("REQ-WEB-016")
def test_wheel_zooms_in_around_the_pointer_and_back_out(big):
    img = open_photo(big)
    box = img.bounding_box()
    # A point a quarter of the way into the photo stays under the pointer.
    px, py = box["x"] + box["width"] / 4, box["y"] + box["height"] / 4
    big.mouse.move(px, py)
    big.mouse.wheel(0, -300)
    z = settled(big)
    assert z["s"] > 1.5
    after = img.bounding_box()
    assert abs((px - after["x"]) / after["width"] - 0.25) < 0.02
    assert abs((py - after["y"]) / after["height"] - 0.25) < 0.02
    for _ in range(10):
        big.mouse.wheel(0, 400)
    assert settled(big) == {"s": 1, "x": 0, "y": 0}
    assert big.evaluate("scrollY") == 0 and big.locator("#viewer.on").count() == 1


@pytest.mark.req("REQ-WEB-016")
def test_zoom_has_limits_and_a_trackpad_pinch_zooms_the_photo_not_the_page(big):
    img = open_photo(big)
    box = img.bounding_box()
    big.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    for _ in range(20):
        big.mouse.wheel(0, -500)
    assert settled(big)["s"] == 8
    big.keyboard.press("0")
    assert settled(big)["s"] == 1
    # Browsers report a trackpad pinch as a wheel event with ctrlKey set.
    pinch = big.evaluate("""() => {
        const img = document.querySelector('#stage img'), r = img.getBoundingClientRect();
        const e = new WheelEvent('wheel', {deltaY: -50, ctrlKey: true, bubbles: true, cancelable: true,
                                           clientX: r.x + r.width / 2, clientY: r.y + r.height / 2});
        img.dispatchEvent(e);
        return e.defaultPrevented; }""")
    assert pinch and settled(big)["s"] > 1


@pytest.mark.req("REQ-WEB-016")
def test_double_click_and_keys_zoom_and_a_zoomed_photo_pans_by_dragging(big):
    big.set_viewport_size({"width": 400, "height": 300})
    img = open_photo(big)
    box = img.bounding_box()
    cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    big.mouse.dblclick(cx, cy)
    z = settled(big)
    assert z["s"] > 1.5
    big.keyboard.press("+")
    zoomed = settled(big)
    assert zoomed["s"] > z["s"]
    before = img.bounding_box()
    big.mouse.move(cx, cy)
    big.mouse.down()
    big.mouse.move(cx + 60, cy + 40, steps=5)
    big.mouse.up()
    moved = img.bounding_box()
    assert moved["x"] - before["x"] > 30 and moved["y"] - before["y"] > 20
    # Panning never pulls the photo's edge into the screen.
    assert moved["x"] <= 0 and moved["y"] <= 0
    big.keyboard.press("-")
    assert settled(big)["s"] < zoomed["s"]
    big.mouse.dblclick(cx, cy)
    assert settled(big) == {"s": 1, "x": 0, "y": 0}


@pytest.mark.req("REQ-WEB-016", "REQ-WEB-003")
def test_zooming_in_loads_the_original_and_the_next_photo_starts_unzoomed(big):
    img = open_photo(big)
    assert "/preview?v=" in img.get_attribute("src")
    shown = img.bounding_box()
    big.mouse.move(shown["x"] + shown["width"] / 2, shown["y"] + shown["height"] / 2)
    big.mouse.wheel(0, -400)
    big.wait_for_function("document.querySelector('#stage img').src.includes('/full')")
    assert settled(big)["s"] > 1.5
    big.keyboard.press("ArrowRight")
    nxt = big.locator("#stage img")
    assert "/preview?v=" in nxt.get_attribute("src")
    assert settled(big) == {"s": 1, "x": 0, "y": 0}
    assert big.errors == []
