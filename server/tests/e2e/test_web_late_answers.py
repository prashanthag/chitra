"""Answers that arrive after the user has moved on (found by exploratory
testing on a slow connection): each must be dropped, never painted over the
screen the user is looking at now."""
import pytest

pytestmark = pytest.mark.e2e

# Answers for URLs containing a key of window.__delay arrive that many ms
# late; window.__late counts the late answers handed back to the app.
SLOW_FETCH = """() => {
  if (window.__delay) return;
  window.__delay = {}; window.__late = 0;
  const f = window.fetch;
  window.fetch = async (input, init) => {
    const url = typeof input === 'string' ? input : input.url;
    const res = await f(input, init);
    for (const [pat, ms] of Object.entries(window.__delay))
      if (url.includes(pat)) { await new Promise(r => setTimeout(r, ms)); window.__late++; }
    return res;
  };
}"""
DELAY_MS = 1500


def slow(page, pattern):
    page.evaluate(SLOW_FETCH)
    page.evaluate("([p, ms]) => { window.__delay[p] = ms; }", [pattern, DELAY_MS])


def after_late_answers(page, n=1):
    """Wait until the late answers reached the app, plus time to paint them."""
    page.wait_for_function(f"window.__late >= {n}", timeout=15_000)
    page.wait_for_timeout(300)


def screen(page):
    return page.evaluate("""() => ({
        view: state.view,
        tiles: [...document.querySelectorAll('#grid .tile')].map(t => t.getAttribute('aria-label')),
        crumb: getComputedStyle(document.querySelector('#crumb')).display,
        status: document.querySelector('#status').textContent})""")


def view(page, name):
    page.click(f'#nav .item[data-view="{name}"]')


def settled_view(page, name):
    """A view's tiles as they are with nothing in flight."""
    view(page, name)
    page.wait_for_timeout(800)
    return screen(page)["tiles"]


@pytest.mark.req("REQ-WEB-014", "REQ-WEB-006")
def test_leaving_an_album_before_it_loads_leaves_photos_alone(web):
    srv = web.server
    with srv.http() as c:
        c.post("/api/user_albums", json={"name": "Trip", "media_ids": [srv.id("party.jpg")]}).raise_for_status()
    photos = settled_view(web, "photos")
    view(web, "albums")
    web.wait_for_selector("#cards .card")
    aid = srv.db("SELECT id FROM albums WHERE name = 'Trip'")[0][0]
    slow(web, f"/api/user_albums/{aid}/media")
    web.locator("#cards .card", has_text="Trip").first.click()
    view(web, "photos")
    after_late_answers(web)
    s = screen(web)
    assert (s["view"], s["crumb"], s["tiles"]) == ("photos", "none", photos)


@pytest.mark.req("REQ-WEB-014")
def test_leaving_people_before_they_load_leaves_the_status_alone(web):
    slow(web, "/api/clusters")
    view(web, "people")
    view(web, "photos")
    after_late_answers(web)
    assert "people" not in screen(web)["status"].lower()


@pytest.mark.req("REQ-WEB-014", "REQ-WEB-007")
def test_an_earlier_search_never_mixes_into_a_later_one(web):
    view(web, "search")
    slow(web, "q=s&")
    web.fill("#searchInput", "s")
    web.wait_for_timeout(600)                   # past the debounce: "s" is in flight
    web.fill("#searchInput", "sunset")
    after_late_answers(web)
    s = screen(web)
    assert s["tiles"] == ["sunset.jpg"]
    assert s["status"].startswith("1 result")


@pytest.mark.req("REQ-WEB-014", "REQ-WEB-007")
def test_search_results_never_land_in_another_view(web):
    videos = settled_view(web, "videos")
    view(web, "search")
    slow(web, "q=beach&")
    web.fill("#searchInput", "beach")
    web.wait_for_timeout(600)
    view(web, "videos")
    after_late_answers(web)
    s = screen(web)
    assert (s["view"], s["tiles"]) == ("videos", videos)
    assert "result" not in s["status"]


@pytest.mark.req("REQ-WEB-014", "REQ-WEB-011")
def test_a_person_opened_then_left_stays_left(web):
    srv = web.server
    with srv.http() as c:
        pid = c.post("/api/persons", json={"name": "Amma"}).json()
        pid = pid.get("id") or pid["person"]["id"]
        c.post(f"/api/persons/{pid}/tag/{srv.id('party.jpg')}").raise_for_status()
    view(web, "people")
    web.wait_for_selector("#cards .card")
    slow(web, f"/api/persons/{pid}/media")
    web.locator("#cards .card", has_text="Amma").click()
    view(web, "favorites")
    after_late_answers(web)
    s = screen(web)
    assert (s["view"], s["crumb"]) == ("favorites", "none")


@pytest.mark.req("REQ-WEB-014", "REQ-WEB-007")
def test_leaving_search_while_still_typing_leaves_the_next_view_alone(web):
    videos = settled_view(web, "videos")
    view(web, "search")
    web.fill("#searchInput", "beach")
    view(web, "videos")                         # inside the typing debounce
    web.wait_for_timeout(1200)
    s = screen(web)
    assert (s["view"], s["tiles"]) == ("videos", videos)


@pytest.mark.req("REQ-WEB-004", "REQ-WEB-014", "REQ-FAV-001")
def test_a_double_tapped_star_ends_as_the_server_says(web):
    web.locator("#grid .tile").first.click()
    web.wait_for_selector("#viewer.on")
    mid = web.evaluate("curItem().id")
    # Only the first favourite answer is slow: it lands after the second.
    web.evaluate("""() => { window.__late = 0; let n = 0; const f = window.fetch;
        window.fetch = async (u, i) => { const r = await f(u, i);
            if (String(u).includes('/favorite') && n++ === 0) {
                await new Promise(res => setTimeout(res, 1200)); window.__late++; }
            return r; }; }""")
    web.click("#vFav")
    web.click("#vFav")
    after_late_answers(web)
    with web.server.http() as c:
        on_server = any(m["id"] == mid for m in c.get("/api/media?favorites=1&per_page=100").json()["items"])
    shown = web.evaluate("document.querySelector('#vFav').classList.contains('on')")
    assert shown == on_server


@pytest.mark.req("REQ-WEB-004", "REQ-WEB-014")
def test_a_star_answer_lands_on_its_own_photo(web):
    web.locator("#grid .tile").first.click()
    web.wait_for_selector("#viewer.on")
    first = web.evaluate("curItem().name")
    slow(web, "/favorite")
    web.click("#vFav")
    web.keyboard.press("ArrowRight")            # on to the next photo before the answer
    after_late_answers(web)
    assert web.evaluate("curItem().name") != first
    assert not web.evaluate("document.querySelector('#vFav').classList.contains('on')")
    starred = web.evaluate("""() => [...document.querySelectorAll('#grid .tile')]
        .filter(t => t.querySelector('.fav')).map(t => t.getAttribute('aria-label'))""")
    assert starred == [first]
