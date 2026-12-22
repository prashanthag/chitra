"""The web app loads the library in a real browser."""
import pytest

pytestmark = pytest.mark.e2e


@pytest.mark.req("REQ-WEB-001")
def test_photos_grid_shows_dated_items_newest_first(web):
    headers = web.locator("#grid .mhead").all_inner_texts()
    assert headers[0] == "June 2024"
    # 6 dated photos + 2 dated videos; the phone upload stays out of the feed
    assert web.locator("#grid .tile").count() == 8
    assert web.errors == []
