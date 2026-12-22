"""GET /api/media: paging, filters, order and the default feed's scope."""
import time

import pytest

import support


def local(y, mo, d, h=12, mi=0):
    return time.mktime((y, mo, d, h, mi, 0, 0, 0, -1))


@pytest.fixture
def feed(library):
    """Seven dated photos a day apart, plus the things the default feed hides."""
    for i in range(7):
        library.photo(f"Cam/p{i}.jpg")
    library.photo("Cam/trashed.jpg")
    library.photo("Cam/archived.jpg")
    library.photo("Cam/locked.jpg")
    library.photo("Cam/undated.jpg")
    library.photo("uploads/2026-01-01/phone.jpg")
    library.video("Cam/clip.mp4")
    library.scan()
    for i in range(7):
        library.set(library.id(f"p{i}.jpg"), taken_at=local(2024, 1, 10 + i), mtime=local(2020, 1, 1))
    library.set(library.id("trashed.jpg"), trashed_at=time.time(), taken_at=local(2024, 2, 1))
    library.set(library.id("archived.jpg"), archived=1, taken_at=local(2024, 2, 1))
    library.set(library.id("locked.jpg"), private_to=1, taken_at=local(2024, 2, 1))
    library.set(library.id("undated.jpg"), taken_at=None, mtime=local(2019, 5, 5))
    library.set(library.id("phone.jpg"), taken_at=local(2024, 3, 1))
    library.set(library.id("clip.mp4"), taken_at=local(2023, 7, 7))
    return library


def get(client, **q):
    r = client.get("/api/media", query_string=q)
    assert r.status_code == 200, r.data[:200]
    return r.get_json()


@pytest.mark.req("REQ-FEED-001", "REQ-FEED-008")
def test_paging_yields_every_item_once(client, feed):
    seen, page = [], 1
    while True:
        d = get(client, page=page, per_page=3)
        assert d["page"] == page and d["per_page"] == 3 and d["total"] == 9
        if not d["items"]:
            break
        seen += [i["name"] for i in d["items"]]
        page += 1
    assert len(seen) == len(set(seen)) == 9
    assert page == 4


@pytest.mark.req("REQ-FEED-001")
@pytest.mark.parametrize("page, per_page, want_page, want_per", [
    (0, 60, 1, 60), (-3, 60, 1, 60), (1, 0, 1, 1), (1, -5, 1, 1), (1, 5000, 1, 200), (None, None, 1, 60),
])
def test_paging_parameters_are_clamped(client, feed, page, per_page, want_page, want_per):
    q = {k: v for k, v in (("page", page), ("per_page", per_page)) if v is not None}
    d = get(client, **q)
    assert (d["page"], d["per_page"]) == (want_page, want_per)


@pytest.mark.req("REQ-FEED-002", "REQ-HTTP-002")
@pytest.mark.parametrize("q", [{"page": "abc"}, {"per_page": "x"}, {"page": "1.5"}, {"per_page": ""}])
def test_non_numeric_paging_is_a_client_error(client, feed, q):
    assert client.get("/api/media", query_string=q).status_code == 400


@pytest.mark.req("REQ-FEED-003")
def test_default_feed_scope(client, feed):
    names = {i["name"] for i in get(client, per_page=200)["items"]}
    assert names == {f"p{i}.jpg" for i in range(7)} | {"undated.jpg", "clip.mp4"}


@pytest.mark.req("REQ-FEED-004")
@pytest.mark.parametrize("q, expected", [
    ({"kind": "video"}, {"clip.mp4"}),
    ({"kind": "photo", "dated": 1}, {f"p{i}.jpg" for i in range(7)}),
    ({"undated": 1}, {"undated.jpg"}),
    ({"archived": 1}, {"archived.jpg"}),
    ({"trashed": 1}, {"trashed.jpg"}),
    ({"album": "uploads"}, {"phone.jpg"}),
    ({"album": "Cam", "dated": 1}, {f"p{i}.jpg" for i in range(7)} | {"clip.mp4"}),
    ({"kind": "bogus", "dated": 1}, {f"p{i}.jpg" for i in range(7)} | {"clip.mp4"}),   # unknown kind: ignored
])
def test_filters(client, feed, q, expected):
    assert {i["name"] for i in get(client, per_page=200, **q)["items"]} == expected


@pytest.mark.req("REQ-FEED-004")
def test_camera_folder_and_favorites_filters(client, feed):
    feed.set(feed.id("p1.jpg"), camera_model="Pixel 8")
    feed.set(feed.id("p2.jpg"), camera_make="Canon")
    feed.set(feed.id("phone.jpg"), camera_model="Pixel 8", source_folder="WhatsApp Images", uploaded=1)
    assert {i["name"] for i in get(client, camera="Pixel 8")["items"]} == {"p1.jpg", "phone.jpg"}
    assert {i["name"] for i in get(client, camera="Canon")["items"]} == {"p2.jpg"}
    assert {i["name"] for i in get(client, album="uploads", folder="WhatsApp Images")["items"]} == {"phone.jpg"}
    assert {i["name"] for i in get(client, folder="WhatsApp Images")["items"]} == {"phone.jpg"}
    client.post(f"/api/media/{feed.id('p3.jpg')}/favorite")
    client.post(f"/api/media/{feed.id('phone.jpg')}/favorite")
    d = get(client, favorites=1)
    assert {i["name"] for i in d["items"]} == {"p3.jpg", "phone.jpg"} and d["total"] == 2
    assert all(i["favorite"] == 1 for i in d["items"])


@pytest.mark.req("REQ-FEED-004")
def test_year_and_month_use_local_calendar(client, library, monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    time.tzset()
    try:
        library.photo("A/newyear.jpg")
        library.photo("A/eve.jpg")
        library.photo("A/june.jpg")
        library.scan()
        library.set(library.id("newyear.jpg"), taken_at=local(2024, 1, 1, 0, 30))
        library.set(library.id("eve.jpg"), taken_at=local(2023, 12, 31, 23, 30))
        library.set(library.id("june.jpg"), taken_at=local(2024, 6, 30, 23, 59))
        assert {i["name"] for i in get(client, year=2024)["items"]} == {"newyear.jpg", "june.jpg"}
        assert {i["name"] for i in get(client, year=2023)["items"]} == {"eve.jpg"}
        assert {i["name"] for i in get(client, year=2024, month=1)["items"]} == {"newyear.jpg"}
        assert {i["name"] for i in get(client, year=2023, month=12)["items"]} == {"eve.jpg"}
        assert {i["name"] for i in get(client, year=2024, month=6)["items"]} == {"june.jpg"}
        assert {i["name"] for i in get(client, year="x")["items"]} == {"newyear.jpg", "eve.jpg", "june.jpg"}
    finally:
        monkeypatch.undo()
        time.tzset()


@pytest.mark.req("REQ-FEED-005")
def test_filename_search(client, feed):
    feed.set(feed.id("p4.jpg"), name="Beach_Day.JPG")
    assert [i["name"] for i in get(client, q="beach")["items"]] == ["Beach_Day.JPG"]
    assert {i["name"] for i in get(client, q="UNDATED")["items"]} == set()       # undated excluded
    assert {i["name"] for i in get(client, q="phone")["items"]} == set()         # uploads excluded
    assert {i["name"] for i in get(client, q="phone", album="uploads")["items"]} == {"phone.jpg"}


@pytest.mark.req("REQ-FEED-005")
@pytest.mark.parametrize("q, expected", [("%", {"100%.jpg"}), ("_", {"a_b.jpg"}), ("p_", set()),
                                         ("100%", {"100%.jpg"}), ("a_b", {"a_b.jpg"}), ("A_B", {"a_b.jpg"})])
def test_search_wildcards_match_literally(client, library, q, expected):
    for n in ("100%.jpg", "a_b.jpg", "axb.jpg", "p1.jpg"):
        library.photo(f"A/{n}")
    library.scan()
    assert {i["name"] for i in get(client, q=q)["items"]} == expected


@pytest.mark.req("REQ-FEED-006")
def test_orders(client, feed):
    assert [i["name"] for i in get(client, dated=1, kind="photo")["items"]] == [f"p{i}.jpg" for i in range(6, -1, -1)]
    feed.set(feed.id("p0.jpg"), added_at=time.time() + 100)
    assert get(client, sort="added")["items"][0]["name"] == "p0.jpg"
    feed.set(feed.id("p5.jpg"), taken_at=None, mtime=local(2021, 1, 1))
    assert [i["name"] for i in get(client, undated=1)["items"]] == ["p5.jpg", "undated.jpg"]
    default = [i["name"] for i in get(client, per_page=200)["items"]]
    assert default.index("p6.jpg") < default.index("clip.mp4") < default.index("p5.jpg") < default.index("undated.jpg")


@pytest.mark.req("REQ-FEED-007")
def test_item_fields(client, feed):
    item = get(client, per_page=1)["items"][0]
    assert set(item) == {"id", "name", "kind", "ext", "mime", "size", "taken_at", "width", "height", "album",
                         "trashed_at", "archived", "edit_version", "added_at", "favorite"}
    assert isinstance(item["favorite"], int) and isinstance(item["edit_version"], int)
