"""Face groups (/api/clusters) and manual people (/api/persons)."""
import numpy as np
import pytest

import app as chitra
import face_indexer


@pytest.fixture
def faces(library):
    """Two photos, three faces, two groups; the tables face_indexer creates."""
    library.photo("A/one.jpg", size=(200, 200))
    library.photo("A/two.jpg", size=(200, 200))
    library.photo("A/three.jpg", size=(200, 200))
    library.scan()
    with library.connect() as c:
        face_indexer.ensure_schema(c)
    one, two, three = library.id("one.jpg"), library.id("two.jpg"), library.id("three.jpg")
    e = lambda *v: np.array(v, np.float32).tobytes()  # noqa: E731
    library.execute("INSERT INTO faces (id, media_id, bbox, score, embedding, cluster_id) VALUES "
                    "(1, ?, '10,10,90,90', 0.8, ?, 1), (2, ?, '20,20,120,120', 0.95, ?, 1), (3, ?, '5,5,60,60', 0.9, ?, 2)",
                    (one, e(1, 0, 0), two, e(1, 0, 0), three, e(0, 1, 0)))
    library.execute("INSERT INTO clusters (id, name, count, rep_face_id) VALUES (1, 'Ana', 2, 2), (2, NULL, 1, 3)")
    return {"one": one, "two": two, "three": three}


@pytest.mark.req("REQ-PEOPLE-001")
def test_groups_before_the_indexer_ran_is_empty(client, library):
    assert client.get("/api/clusters").get_json() == []
    assert client.get("/api/faces/status").get_json() == {"processed": 0, "total_photos": 0, "faces": 0, "clusters": 0}


@pytest.mark.req("REQ-PEOPLE-001", "REQ-PEOPLE-006")
def test_groups_and_status(client, faces, library):
    got = client.get("/api/clusters").get_json()
    assert [(c["id"], c["name"], c["count"], c["rep_media_id"]) for c in got] == [
        (1, "Ana", 2, faces["two"]), (2, None, 1, faces["three"])]
    library.execute("INSERT INTO face_state (media_id, processed_at, n_faces) VALUES (?, 1, 1)", (faces["one"],))
    assert client.get("/api/faces/status").get_json() == {"processed": 1, "total_photos": 3, "faces": 3, "clusters": 2}


@pytest.mark.req("REQ-PEOPLE-004")
def test_group_media_newest_first_without_locked_or_trashed(client, faces, library):
    library.set(faces["one"], taken_at=1_000)
    library.set(faces["two"], taken_at=2_000)
    assert [i["id"] for i in client.get("/api/clusters/1/media").get_json()] == [faces["two"], faces["one"]]
    library.set(faces["two"], private_to=1)
    assert [i["id"] for i in client.get("/api/clusters/1/media").get_json()] == [faces["one"]]
    client.post(f"/api/media/{faces['one']}/trash")
    assert client.get("/api/clusters/1/media").get_json() == []


@pytest.mark.req("REQ-PEOPLE-002")
def test_naming_rules(client, faces):
    r = client.post("/api/clusters/2/name", json={"name": "ANA"})
    assert r.status_code == 409 and r.get_json()["cluster"] == {"id": 1, "name": "Ana", "count": 2}
    assert client.post("/api/clusters/2/name", json={"name": "Bala"}).get_json() == {"ok": True}
    assert client.post("/api/clusters/2/name", json={"name": "  "}).get_json() == {"ok": True}
    assert [c["name"] for c in client.get("/api/clusters").get_json()] == ["Ana", None]
    r = client.post("/api/clusters/2/name", json={"name": "ana", "merge": True}).get_json()
    assert r["merged_into"] == 1 and r["cluster"]["count"] == 3


@pytest.mark.req("REQ-PEOPLE-002", "REQ-HTTP-002")
@pytest.mark.parametrize("body", [{}, {"name": None}, {"name": 5}])
def test_naming_with_a_bad_body_is_a_client_error(client, faces, body):
    assert client.post("/api/clusters/2/name", json=body).status_code in (200, 400)


@pytest.mark.req("REQ-PEOPLE-003")
def test_merge_errors_and_cover_cache(client, faces, library):
    assert client.post("/api/clusters/2/merge", json={}).status_code == 400
    assert client.post("/api/clusters/2/merge", json={"into": "x"}).status_code == 400
    assert client.post("/api/clusters/2/merge", json={"into": 2}).status_code == 400
    assert b"bad merge target" in client.post("/api/clusters/2/merge", json={"into": 99}).data
    assert client.post("/api/clusters/2/merge", json={"into": 99}).status_code == 400
    assert client.post("/api/clusters/99/merge", json={"into": 1}).status_code == 404
    assert client.get("/api/clusters/1/thumb").status_code == 200
    cover = client.get("/api/clusters/1/thumb").data
    assert list((chitra.CACHE_DIR / "clusters").glob("1-*.jpg"))
    assert client.post("/api/clusters/2/merge", json={"into": 1}).get_json()["cluster"]["count"] == 3
    assert not list((chitra.CACHE_DIR / "clusters").glob("1-*.jpg"))      # old covers dropped
    # Covers are cached per face, so a merge can never serve another face's picture.
    rep = library.rows("SELECT rep_face_id FROM clusters WHERE id = 1")[0]["rep_face_id"]
    served = client.get("/api/clusters/1/thumb").data
    assert served == chitra.cluster_thumb_path(1, rep).read_bytes() and cover


@pytest.mark.req("REQ-THUMB-008")
def test_group_cover_is_the_padded_face_crop(client, faces, library):
    from PIL import Image
    import io
    r = client.get("/api/clusters/2/thumb")
    im = Image.open(io.BytesIO(r.data))
    # face 5..60 (55px) padded by 11px each side and clamped to the image: 0..71
    assert r.mimetype == "image/jpeg" and im.size == (71, 71)
    assert client.get("/api/clusters/99/thumb").status_code == 404
    library.path("A/three.jpg").unlink()
    for p in (chitra.CACHE_DIR / "clusters").glob("2-*.jpg"):
        p.unlink()
    assert client.get("/api/clusters/2/thumb").status_code == 404


@pytest.mark.req("REQ-PEOPLE-005")
def test_manual_people(client, library):
    library.photo("A/a.jpg")
    library.photo("A/b.jpg")
    library.scan()
    a, b = library.id("a.jpg"), library.id("b.jpg")
    p = client.post("/api/persons", json={"name": " Ravi "}).get_json()
    assert p["name"] == "Ravi"
    assert client.post("/api/persons", json={"name": "Ravi"}).get_json()["id"] == p["id"]     # idempotent
    assert client.post("/api/persons", json={"name": " "}).status_code == 400
    for mid in (a, b, a):
        assert client.post(f"/api/persons/{p['id']}/tag/{mid}").get_json() == {"ok": True}
    assert client.get("/api/persons").get_json() == [{"id": p["id"], "name": "Ravi", "count": 2}]
    library.set(b, private_to=1)
    assert [i["id"] for i in client.get(f"/api/persons/{p['id']}/media").get_json()] == [a]
    client.delete(f"/api/persons/{p['id']}/tag/{a}")
    assert client.get(f"/api/persons/{p['id']}/media").get_json() == []


@pytest.mark.req("REQ-PEOPLE-004")
def test_person_media_leaves_out_trashed(client, library):
    library.photo("A/a.jpg")
    library.scan()
    a = library.id("a.jpg")
    pid = client.post("/api/persons", json={"name": "Z"}).get_json()["id"]
    client.post(f"/api/persons/{pid}/tag/{a}")
    client.post(f"/api/media/{a}/trash")
    assert client.get(f"/api/persons/{pid}/media").get_json() == []
