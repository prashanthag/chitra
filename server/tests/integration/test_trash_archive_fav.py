"""Trash, restore, permanent delete, the 60-day purge, archive, favourites."""
import time

import pytest

import app as chitra


@pytest.fixture
def three(library):
    for n in ("a", "b", "c"):
        library.photo(f"A/{n}.jpg")
    library.scan()
    return [library.id(f"{n}.jpg") for n in "abc"]


@pytest.mark.req("REQ-TRASH-001")
def test_single_trash_and_restore(client, library, three):
    a = three[0]
    r = client.post(f"/api/media/{a}/trash")
    assert r.get_json() == {"ok": True, "trashed": True}
    assert library.row(a)["trashed_at"] > time.time() - 5
    assert a not in [i["id"] for i in client.get("/api/media").get_json()["items"]]
    assert [i["id"] for i in client.get("/api/media?trashed=1").get_json()["items"]] == [a]
    assert client.post(f"/api/media/{a}/restore").get_json() == {"ok": True, "trashed": False}
    assert library.row(a)["trashed_at"] is None


@pytest.mark.req("REQ-TRASH-001")
def test_batch_counts_rows_changed(client, three):
    assert client.post("/api/media/batch_trash", json={"ids": three + ["nope"]}).get_json()["count"] == 3
    assert client.post("/api/media/batch_restore", json={"ids": three[:2]}).get_json()["count"] == 2
    assert client.post("/api/media/batch_trash", json={"ids": []}).get_json()["count"] == 0
    for bad in ({}, {"ids": "a"}, {"ids": None}, {"ids": {"a": 1}}):
        assert client.post("/api/media/batch_trash", json=bad).status_code == 400
    assert client.post("/api/media/batch_trash", data="not json", content_type="text/plain").status_code == 400


@pytest.mark.req("REQ-TRASH-002")
def test_permanent_delete_only_from_trash_and_removes_everything(client, library, three):
    a, b, _ = three
    client.get(f"/api/media/{a}/thumb")
    client.get(f"/api/media/{a}/preview")
    aid = client.post("/api/user_albums", json={"name": "x", "media_ids": [a, b]}).get_json()["album"]["id"]
    assert client.post("/api/media/batch_delete", json={"ids": [a, b]}).get_json()["count"] == 0   # not trashed
    assert library.path("A/a.jpg").exists()
    client.post("/api/media/batch_trash", json={"ids": [a]})
    assert client.post("/api/media/batch_delete", json={"ids": [a, b]}).get_json()["count"] == 1
    assert not library.path("A/a.jpg").exists() and library.path("A/b.jpg").exists()
    assert library.rows("SELECT id FROM media WHERE id = ?", (a,)) == []
    assert list(chitra.THUMB_DIR.glob(f"{a}*")) == [] and not chitra.preview_path_for(a).exists()
    assert [r["media_id"] for r in library.rows("SELECT media_id FROM album_media WHERE album_id = ?", (aid,))] == [b]


@pytest.mark.req("REQ-TRASH-002")
def test_a_file_that_cannot_be_removed_keeps_its_row(client, library, three, monkeypatch):
    a = three[0]
    client.post(f"/api/media/{a}/trash")
    real = chitra.Path.unlink

    def unlink(self, *args, **kw):
        if self.name == "a.jpg":
            raise PermissionError("read-only disk")
        return real(self, *args, **kw)
    monkeypatch.setattr(chitra.Path, "unlink", unlink)
    assert client.post("/api/media/batch_delete", json={"ids": [a]}).get_json()["count"] == 0
    assert library.row(a)["trashed_at"] is not None


@pytest.mark.req("REQ-TRASH-004")
def test_permanent_delete_forgets_favourite_tags_and_faces(client, library, three):
    a = three[0]
    client.post(f"/api/media/{a}/favorite")
    pid = client.post("/api/persons", json={"name": "Ana"}).get_json()["id"]
    client.post(f"/api/persons/{pid}/tag/{a}")
    library.execute("CREATE TABLE IF NOT EXISTS faces (id INTEGER PRIMARY KEY, media_id TEXT, bbox TEXT, score REAL,"
                    " embedding BLOB, cluster_id INTEGER)")
    library.execute("INSERT INTO faces (media_id, bbox, score, embedding) VALUES (?, '0,0,1,1', 0.9, x'00')", (a,))
    client.post(f"/api/media/{a}/trash")
    client.post("/api/media/batch_delete", json={"ids": [a]})
    assert library.rows("SELECT * FROM favorites WHERE media_id = ?", (a,)) == []
    assert library.rows("SELECT * FROM person_media WHERE media_id = ?", (a,)) == []
    assert library.rows("SELECT * FROM faces WHERE media_id = ?", (a,)) == []
    assert client.get("/api/persons").get_json()[0]["count"] == 0


@pytest.mark.req("REQ-TRASH-003")
def test_purge_after_60_days_only(library, three):
    a, b, c = three
    library.set(a, trashed_at=time.time() - 61 * 86400)
    library.set(b, trashed_at=time.time() - 59 * 86400)
    chitra.auto_purge_trash()
    assert not library.path("A/a.jpg").exists() and library.path("A/b.jpg").exists()
    assert [r["id"] for r in library.rows("SELECT id FROM media ORDER BY name")] == [b, c]


@pytest.mark.req("REQ-TRASH-003", "REQ-TRASH-004")
def test_purge_also_forgets_favourites(client, library, three):
    a = three[0]
    client.post(f"/api/media/{a}/favorite")
    library.set(a, trashed_at=time.time() - 90 * 86400)
    chitra.auto_purge_trash()
    assert library.rows("SELECT * FROM favorites") == []


@pytest.mark.req("REQ-TRASH-003")
def test_purge_never_runs_in_read_only_mode(library, three, monkeypatch):
    monkeypatch.setattr(chitra, "READ_ONLY", True)
    library.set(three[0], trashed_at=1.0)
    chitra.auto_purge_trash()
    assert library.path("A/a.jpg").exists()


@pytest.mark.req("REQ-TRASH-003")
def test_purge_loop_survives_errors(monkeypatch):
    calls = []

    def boom():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("disk")
        raise SystemExit                        # stop the loop on the second round
    monkeypatch.setattr(chitra, "auto_purge_trash", boom)
    monkeypatch.setattr(chitra.time, "sleep", lambda s: None)
    monkeypatch.setattr(chitra.threading, "Thread",
                        lambda target, **k: type("T", (), {"start": lambda self: target()})())
    with pytest.raises(SystemExit):
        chitra.start_purge_loop()
    assert calls == [1, 1]


@pytest.mark.req("REQ-ARCH-001")
def test_archive_toggle(client, three):
    a = three[0]
    assert client.post(f"/api/media/{a}/archive").get_json() == {"ok": True, "archived": True}
    assert a not in [i["id"] for i in client.get("/api/media").get_json()["items"]]
    assert [i["id"] for i in client.get("/api/media?archived=1").get_json()["items"]] == [a]
    assert client.post(f"/api/media/{a}/archive").get_json() == {"ok": True, "archived": False}
    assert client.post("/api/media/0123456789abcdef/archive").status_code == 404


@pytest.mark.req("REQ-FAV-001")
def test_favourite_toggle(client, three):
    a = three[0]
    assert client.post(f"/api/media/{a}/favorite").get_json() == {"ok": True, "favorite": True}
    assert [i["id"] for i in client.get("/api/media?favorites=1").get_json()["items"]] == [a]
    assert client.post(f"/api/media/{a}/favorite").get_json() == {"ok": True, "favorite": False}
    assert client.get("/api/media?favorites=1").get_json()["items"] == []


@pytest.mark.req("REQ-TRASH-004", "REQ-PEOPLE-001")
def test_permanent_delete_recounts_face_groups_and_drops_empty_ones(client, library, three):
    """Pinned by mutation testing: the face-group half of permanent deletion."""
    import face_indexer
    a, b, _ = three
    conn = library.connect()
    face_indexer.ensure_schema(conn)
    faces = {}
    for key, media, score, cid in (("a1", a, 0.95, 1), ("b1", b, 0.60, 1), ("a2", a, 0.90, 2)):
        faces[key] = conn.execute("INSERT INTO faces (media_id, bbox, score, embedding, cluster_id) "
                                  "VALUES (?, '0,0,90,90', ?, x'00', ?)", (media, score, cid)).lastrowid
    conn.executemany("INSERT INTO clusters (id, name, count, rep_face_id) VALUES (?, ?, ?, ?)",
                     [(1, "Ana", 2, faces["a1"]), (2, None, 1, faces["a2"])])
    conn.commit()
    conn.close()
    covers = [chitra.cluster_thumb_path(1, faces["a1"]), chitra.cluster_thumb_path(2, faces["a2"])]
    for c in covers:
        c.parent.mkdir(parents=True, exist_ok=True)
        c.write_bytes(b"old cover")
    client.post(f"/api/media/{a}/trash")
    assert client.post("/api/media/batch_delete", json={"ids": [a]}).get_json()["count"] == 1
    assert library.rows("SELECT id, count, rep_face_id FROM clusters") == [
        {"id": 1, "count": 1, "rep_face_id": faces["b1"]}]            # re-counted, new cover; group 2 gone
    assert not any(c.exists() for c in covers)                        # cached covers rebuilt on demand
