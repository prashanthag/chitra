"""/api/timeline and /api/memories."""
import time

import pytest

import app as chitra


def local(y, mo, d, h=12, mi=0):
    return time.mktime((y, mo, d, h, mi, 0, 0, 0, -1))


@pytest.fixture
def ist(monkeypatch):
    """Run as a server in India (UTC+5:30), where the owner lives."""
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.req("REQ-TL-001")
def test_timeline_counts_by_month_newest_first_without_locked(client, library):
    for n in ("a", "b", "c", "d"):
        library.photo(f"A/{n}.jpg")
    library.scan()
    library.set(library.id("a.jpg"), taken_at=local(2024, 5, 10))
    library.set(library.id("b.jpg"), taken_at=local(2024, 5, 20))
    library.set(library.id("c.jpg"), taken_at=local(2023, 1, 5))
    library.set(library.id("d.jpg"), taken_at=local(2024, 5, 15), private_to=1)
    assert client.get("/api/timeline").get_json() == [{"y": "2024", "m": "05", "n": 2}, {"y": "2023", "m": "01", "n": 1}]


@pytest.mark.req("REQ-TL-002")
def test_timeline_counts_what_the_feed_shows(client, library):
    for n in ("live", "trashed", "archived"):
        library.photo(f"A/{n}.jpg")
    library.scan()
    for n in ("live", "trashed", "archived"):
        library.set(library.id(f"{n}.jpg"), taken_at=local(2024, 5, 10))
    library.set(library.id("trashed.jpg"), trashed_at=time.time())
    library.set(library.id("archived.jpg"), archived=1)
    feed_total = client.get("/api/media", query_string={"dated": 1}).get_json()["total"]
    assert sum(b["n"] for b in client.get("/api/timeline").get_json()) == feed_total == 1


@pytest.mark.req("REQ-TL-002")
def test_timeline_months_agree_with_the_month_filter(client, library, ist):
    library.photo("A/newyear.jpg")
    library.scan()
    library.set(library.id("newyear.jpg"), taken_at=local(2024, 1, 1, 0, 30))
    assert client.get("/api/timeline").get_json() == [{"y": "2024", "m": "01", "n": 1}]
    assert client.get("/api/media", query_string={"year": 2024, "month": 1}).get_json()["total"] == 1


@pytest.mark.req("REQ-MEM-001")
def test_memories_groups_this_day_in_past_years(client, library):
    now = time.localtime()
    for n in ("y1", "y2a", "y2b", "other", "trashed", "locked"):
        library.photo(f"A/{n}.jpg")
    library.scan()
    same_day = lambda y: local(y, now.tm_mon, now.tm_mday, 12)  # noqa: E731
    library.set(library.id("y1.jpg"), taken_at=same_day(now.tm_year - 1))
    library.set(library.id("y2a.jpg"), taken_at=same_day(now.tm_year - 2))
    library.set(library.id("y2b.jpg"), taken_at=same_day(now.tm_year - 2) + 60)
    library.set(library.id("other.jpg"), taken_at=same_day(now.tm_year - 1) + 3 * 86400)
    library.set(library.id("trashed.jpg"), taken_at=same_day(now.tm_year - 3), trashed_at=time.time())
    library.set(library.id("locked.jpg"), taken_at=same_day(now.tm_year - 4), private_to=1)
    d = client.get("/api/memories").get_json()
    assert d["month_day"] == f"{now.tm_mon:02d}-{now.tm_mday:02d}"
    assert [(g["year"], g["title"], sorted(i["name"] for i in g["items"])) for g in d["groups"]] == [
        (str(now.tm_year - 1), "Memories", ["y1.jpg"]),
        (str(now.tm_year - 2), "Memories", ["y2a.jpg", "y2b.jpg"]),
    ]


@pytest.mark.req("REQ-MEM-002")
def test_memories_use_the_local_day(client, library, ist):
    """An early-morning photo in India falls on the previous day in UTC."""
    now = time.localtime()
    library.photo("A/dawn.jpg")
    library.scan()
    library.set(library.id("dawn.jpg"), taken_at=local(now.tm_year - 1, now.tm_mon, now.tm_mday, 3, 0))
    groups = client.get("/api/memories").get_json()["groups"]
    assert [i["name"] for g in groups for i in g["items"]] == ["dawn.jpg"]


@pytest.mark.req("REQ-MEM-003")
def test_archived_items_are_not_memories(client, library):
    now = time.localtime()
    library.photo("A/arch.jpg")
    library.scan()
    library.set(library.id("arch.jpg"), taken_at=local(now.tm_year - 1, now.tm_mon, now.tm_mday), archived=1)
    assert client.get("/api/memories").get_json()["groups"] == []


@pytest.mark.req("REQ-MEM-004")
def test_memory_titles_come_from_clip_when_available(client, library, monkeypatch):
    now = time.localtime()
    library.photo("A/m.jpg")
    library.scan()
    library.set(library.id("m.jpg"), taken_at=local(now.tm_year - 1, now.tm_mon, now.tm_mday))
    seen = []
    monkeypatch.setattr(chitra, "_memory_title_for", lambda ids: seen.append(ids) or "Beach Trip")
    g = client.get("/api/memories").get_json()["groups"]
    assert g[0]["title"] == "Beach Trip" and seen == [[library.id("m.jpg")]]


@pytest.mark.req("REQ-MEM-005", "REQ-HTTP-002")
def test_malformed_days_is_a_client_error(client, library):
    assert client.get("/api/memories?days=x").status_code == 400
