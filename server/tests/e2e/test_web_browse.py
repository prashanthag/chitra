"""Browsing the library in the web app."""
import time

import pytest

import support

pytestmark = pytest.mark.e2e


def view(page, name):
    page.click(f'#nav .item[data-view="{name}"]')


def tiles(page):
    return page.locator("#grid .tile")


@pytest.mark.req("REQ-WEB-001")
def test_month_sections_newest_first(web):
    heads = web.locator("#grid .mhead").all_inner_texts()
    assert heads == ["June 2024", "December 2023", "January 2022", "July 2021", "March 2019", "August 1998"]


@pytest.mark.req("REQ-WEB-001")
def test_infinite_scroll_loads_the_whole_feed(live, page):
    def seed(media):
        for i in range(150):
            support.jpeg(media / f"Bulk/{i:03d}.jpg", size=(24, 24), color=(i, 100, 200 - i),
                         taken=f"2020:01:{1 + i % 28:02d} {i % 24:02d}:00:00")
    srv = live(seed=seed)
    page.goto(srv.url)
    page.wait_for_selector("#grid .tile")
    assert tiles(page).count() == 80
    for _ in range(10):
        page.locator("#main").evaluate("m => m.scrollTo(0, m.scrollHeight)")
        page.wait_for_timeout(200)
        if tiles(page).count() == 150:
            break
    assert tiles(page).count() == 150
    assert page.locator("#status").inner_text() == "150 shown"


@pytest.mark.req("REQ-WEB-002")
def test_sidebar_views(web):
    srv = web.server
    with srv.http() as c:
        c.post(f"/api/media/{srv.id('beach.jpg')}/favorite")
    srv.db("UPDATE media SET taken_at = NULL WHERE name = 'old-family.jpg'")
    view(web, "favorites")
    web.wait_for_selector("#grid .tile")
    assert tiles(web).count() == 1
    view(web, "videos")
    web.wait_for_function("document.querySelectorAll('#grid .tile .badge').length == 2")
    view(web, "uploads")
    web.wait_for_selector("#grid .mhead")
    assert web.locator("#grid .mhead").first.inner_text().startswith("Uploaded ")
    assert tiles(web).count() == 1
    view(web, "unknown-photos")
    web.wait_for_selector("#grid .tile")
    assert tiles(web).count() == 1 and web.locator("#grid .mhead").count() == 0
    view(web, "cameras")
    web.wait_for_selector("#cards .card")
    labels = web.locator("#cards .card .nm").all_inner_texts()
    assert "Pixel 8" in labels and "iPhone 13" in labels
    web.locator("#cards .card", has_text="Pixel 8").click()
    web.wait_for_selector("#grid .tile")
    assert tiles(web).count() == 3
    assert web.errors == []


@pytest.mark.req("REQ-WEB-002", "REQ-WEB-006")
def test_albums_view_sections(web):
    view(web, "albums")
    web.wait_for_selector("#cards .sect")
    assert web.locator("#cards .sect").all_inner_texts() == ["My albums", "Folders"]
    folders = web.locator("#cards .card[data-album] .nm").all_inner_texts()
    assert {"Pixel 8", "Canon", "Scans", "iPhone", "Drone", "uploads"} <= set(folders)
    web.locator("#cards .card[data-album='Canon']").click()
    web.wait_for_selector("#grid .tile")
    assert tiles(web).count() == 1


@pytest.mark.req("REQ-WEB-012")
def test_page_reloads_when_the_server_ships_a_new_ui(web):
    web.evaluate("window.__marker = 1")
    real = web.server.health()["ui_version"]

    def newer(route):
        body = {**web.server.health(), "ui_version": real + 1}
        route.fulfill(json=body)
    web.route("**/api/health", newer)
    with web.expect_navigation(timeout=15_000):
        web.evaluate("refreshHealth()")
    assert web.evaluate("window.__marker") is None
