"""Folder albums (/api/albums) and manual albums (/api/user_albums)."""
import time

import pytest


def local(y, mo, d):
    return time.mktime((y, mo, d, 12, 0, 0, 0, 0, -1))


@pytest.mark.req("REQ-ALB-001")
def test_folder_albums_and_phone_folders(client, library):
    for rel in ("Trip/a.jpg", "Trip/b.jpg", "Trip/trashed.jpg", "Trip/locked.jpg", "root.jpg",
                "uploads/d/w1.jpg", "uploads/d/w2.jpg", "uploads/d/c1.jpg"):
        library.photo(rel)
    library.scan()
    library.set(library.id("a.jpg"), taken_at=local(2020, 1, 1))
    library.set(library.id("b.jpg"), taken_at=local(2021, 1, 1))
    library.set(library.id("trashed.jpg"), taken_at=local(2025, 1, 1), trashed_at=time.time())
    library.set(library.id("locked.jpg"), taken_at=local(2025, 1, 1), private_to=1)
    for n in ("w1", "w2"):
        library.set(library.id(f"{n}.jpg"), uploaded=1, source_folder="WhatsApp Images", source_device="Fold6")
    library.set(library.id("c1.jpg"), uploaded=1, source_folder="Camera", source_device="Fold6")
    out = client.get("/api/albums").get_json()
    folders = [a for a in out if "folder" not in a]
    phones = [a for a in out if "folder" in a]
    assert [(a["album"], a["count"]) for a in folders] == [("Trip", 2), ("_root", 1), ("uploads", 3)]
    assert folders[0]["cover"] == library.id("b.jpg")              # newest live item
    assert [(a["folder"], a["device"], a["count"]) for a in phones] == [("WhatsApp Images", "Fold6", 2), ("Camera", "Fold6", 1)]
    assert all(a["album"] == "uploads" for a in phones)


@pytest.fixture
def ids(library):
    for n in ("a", "b", "c"):
        library.photo(f"A/{n}.jpg")
    library.scan()
    library.set(library.id("a.jpg"), taken_at=local(2020, 1, 1))
    library.set(library.id("b.jpg"), taken_at=local(2022, 1, 1))
    library.set(library.id("c.jpg"), taken_at=local(2021, 1, 1))
    return {n: library.id(f"{n}.jpg") for n in "abc"}


def mk(client, **body):
    r = client.post("/api/user_albums", json=body)
    assert r.status_code == 200, r.data
    return r.get_json()["album"]


@pytest.mark.req("REQ-UALB-001")
def test_create_with_items_trimmed_and_capped_name(client, ids):
    a = mk(client, name="  Diwali  ", media_ids=[ids["a"], ids["b"], "nope", "", None])
    assert (a["name"], a["count"], a["cover"], a["locked"], a["sealed"]) == ("Diwali", 2, ids["b"], False, False)
    long = mk(client, name="x" * 500)
    assert len(long["name"]) == 120
    for bad in ({}, {"name": ""}, {"name": "   "}, {"name": None}):
        assert client.post("/api/user_albums", json=bad).status_code == 400


@pytest.mark.req("REQ-UALB-001")
def test_add_remove_cover_rename_delete(client, library, ids):
    a = mk(client, name="Trip", media_ids=[ids["a"]])
    r = client.post(f"/api/user_albums/{a['id']}/items", json={"ids": [ids["a"], ids["b"], ids["c"], "nope"]}).get_json()
    assert r["added"] == 2 and r["album"]["count"] == 3
    items = client.get(f"/api/user_albums/{a['id']}/media").get_json()
    assert [i["id"] for i in items] == [ids["b"], ids["c"], ids["a"]]          # newest first
    assert all({"favorite", "edit_version", "album_added_at"} <= set(i) for i in items)
    assert client.post(f"/api/user_albums/{a['id']}", json={"cover_id": "nope"}).status_code == 400
    r = client.post(f"/api/user_albums/{a['id']}", json={"cover_id": ids["a"], "name": "Trip 2020"}).get_json()["album"]
    assert (r["cover"], r["name"]) == (ids["a"], "Trip 2020")
    r = client.delete(f"/api/user_albums/{a['id']}/items", json={"ids": [ids["a"]]}).get_json()
    assert r["removed"] == 1 and r["album"]["cover"] == ids["b"]              # cover falls back
    assert client.post(f"/api/user_albums/{a['id']}", json={"cover_id": None}).status_code == 200
    assert client.delete(f"/api/user_albums/{a['id']}").get_json() == {"ok": True}
    assert client.get(f"/api/user_albums/{a['id']}").status_code == 404
    assert library.path("A/a.jpg").exists()                                    # photos stay


@pytest.mark.req("REQ-UALB-001")
@pytest.mark.parametrize("method, path, body", [
    ("get", "/api/user_albums/999", None), ("post", "/api/user_albums/999", {"name": "x"}),
    ("delete", "/api/user_albums/999", None), ("get", "/api/user_albums/999/media", None),
    ("post", "/api/user_albums/999/items", {"ids": []}), ("delete", "/api/user_albums/999/items", {"ids": []}),
    ("post", "/api/user_albums/999/share", None),
])
def test_unknown_album_is_404(client, library, method, path, body):
    assert getattr(client, method)(path, json=body).status_code == 404


@pytest.mark.req("REQ-UALB-002")
def test_listing_most_recently_changed_first_with_contains(client, ids):
    first = mk(client, name="first", media_ids=[ids["a"]])
    second = mk(client, name="second")
    time.sleep(0.01)
    client.post(f"/api/user_albums/{first['id']}/items", json={"ids": [ids["b"]]})   # touches it
    lst = client.get("/api/user_albums", query_string={"media_id": ids["a"]}).get_json()
    assert [(x["name"], x["contains"]) for x in lst] == [("first", True), ("second", False)]
    assert "contains" not in client.get("/api/user_albums").get_json()[0]


@pytest.mark.req("REQ-UALB-003")
def test_counts_and_contents_skip_trashed_and_locked(client, library, ids):
    a = mk(client, name="x", media_ids=list(ids.values()))
    client.post(f"/api/user_albums/{a['id']}", json={"cover_id": ids["b"]})
    client.post(f"/api/media/{ids['b']}/trash")
    library.set(ids["c"], private_to=1)
    album = client.get(f"/api/user_albums/{a['id']}").get_json()
    assert album["count"] == 1 and album["cover"] == ids["a"]
    assert [i["id"] for i in client.get(f"/api/user_albums/{a['id']}/media").get_json()] == [ids["a"]]
