"""What the user did to a photo (locked it, trashed it, put it in an album)
must outlive a disk that comes and goes, and requests that overlap."""
from __future__ import annotations

import os
import shutil
import threading
import time

import pytest

import app as chitra
import support
from conftest import new_client


def lock_trash_album(library, client):
    for i, n in enumerate(("locked.jpg", "trashed.jpg", "album.jpg", "plain.jpg")):
        library.photo(f"A/{n}", color=(40 * i, 90, 10))
    library.scan()
    ids = {n: library.id(f"{n}.jpg") for n in ("locked", "trashed", "album", "plain")}
    library.set(ids["locked"], private_to=1, archived=1)
    library.set(ids["trashed"], trashed_at=1234.5)
    aid = client.post("/api/user_albums", json={"name": "Trip", "media_ids": [ids["album"]]}).get_json()["album"]["id"]
    return ids, aid


def check_restored(library, ids, aid, trashed_again=True):
    assert (library.row(ids["locked"])["private_to"], library.row(ids["locked"])["archived"]) == (1, 1)
    at = library.row(ids["trashed"])["trashed_at"]          # in the trash; its 60 days start again
    assert time.time() - at < 60 if trashed_again else at == 1234.5
    assert library.row(ids["plain"])["private_to"] is None and library.row(ids["plain"])["trashed_at"] is None
    assert [r["media_id"] for r in library.rows("SELECT media_id FROM album_media WHERE album_id = ?", (aid,))] == [ids["album"]]


def upload(client, tmp_path, name="up.jpg", **kw):
    with open(support.jpeg(tmp_path / name, **kw), "rb") as fh:
        return client.post("/api/upload", data={"file": (fh, name)}, content_type="multipart/form-data")


@pytest.mark.req("REQ-SCAN-014", "REQ-LOCK-008")
def test_an_upload_while_the_disk_is_away_does_not_unlock_or_untrash_anything(library, client, tmp_path):
    ids, aid = lock_trash_album(library, client)
    away = tmp_path / "away"
    library.media.rename(away)
    library.media.mkdir()                                   # the bare mount point
    assert upload(client, tmp_path, color=(1, 2, 200)).status_code == 200
    library.scan()
    shutil.rmtree(library.media)
    away.rename(library.media)
    library.scan()
    check_restored(library, ids, aid)


@pytest.mark.req("REQ-SCAN-014", "REQ-LOCK-008")
def test_a_photo_that_moved_keeps_its_id_and_state_when_it_comes_back(library, client):
    ids, aid = lock_trash_album(library, client)
    assert client.post("/api/media/move", json={"ids": [ids["album"]], "album": "B"}).get_json()["moved"] == 1
    client.post(f"/api/media/{ids['album']}/favorite")
    (library.media / "B").rename(library.media / ".B")
    library.scan()
    assert not library.rows("SELECT 1 FROM media WHERE id = ?", (ids["album"],))
    (library.media / ".B").rename(library.media / "B")
    library.scan()
    check_restored(library, ids, aid, trashed_again=False)
    assert [i["id"] for i in client.get("/api/media?favorites=1").get_json()["items"]] == [ids["album"]]


@pytest.mark.req("REQ-SCAN-015")
@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs a folder this user cannot read")
def test_an_unreadable_folder_is_not_a_deleted_one(library, client):
    ids, aid = lock_trash_album(library, client)
    library.photo("C/other.jpg")
    folder = library.path("A")
    folder.chmod(0)
    try:
        library.scan()
        assert len(library.rows("SELECT id FROM media WHERE album = 'A'")) == 4      # not even dropped
    finally:
        folder.chmod(0o755)
    library.scan()
    check_restored(library, ids, aid, trashed_again=False)


@pytest.mark.req("REQ-SCAN-014", "REQ-FAV-001")
def test_a_different_photo_at_a_vanished_ones_path_starts_clean(library, client):
    library.photo("A/keep.jpg")
    p = library.photo("A/a.jpg", color=(200, 0, 0))
    library.scan()
    mid = library.id("a.jpg")
    client.post(f"/api/media/{mid}/favorite")
    library.set(mid, trashed_at=5.0)
    p.unlink()
    library.scan()
    library.photo("A/a.jpg", color=(0, 0, 200), size=(90, 70))
    library.scan()
    new = library.row(library.id("a.jpg"))
    assert new["trashed_at"] is None
    assert client.get("/api/media?favorites=1").get_json()["items"] == []


@pytest.fixture
def during_save(monkeypatch):
    """Run a request while an edit is about to write its result."""
    def arm(call):
        real, t = chitra._atomic_save_image, []

        def slow(*a, **kw):
            if not t:
                t.append(threading.Thread(target=call))
                t[0].start()
                t[0].join(0.5)                               # done, or waiting for the edit
            return real(*a, **kw)
        monkeypatch.setattr(chitra, "_atomic_save_image", slow)
        return t
    return arm


@pytest.mark.req("REQ-EDIT-006", "REQ-ORG-002")
def test_moving_a_photo_while_it_is_being_edited(library, client, during_save):
    library.photo("A/a.jpg", size=(200, 100))
    library.scan()
    mid = library.id("a.jpg")
    t = during_save(lambda: new_client().post("/api/media/move", json={"ids": [mid], "album": "B"}))
    assert client.post(f"/api/media/{mid}/edit", json={"rotate": 90}).status_code == 200
    t[0].join()
    assert not library.path("A/a.jpg").exists()              # no stray (possibly locked) copy
    row = library.row(mid)
    assert row["album"] == "B" and chitra.quick_hash_file(chitra.Path(row["path"])) == row["content_hash"]


@pytest.mark.req("REQ-EDIT-006", "REQ-TRASH-002")
def test_deleting_a_photo_while_it_is_being_edited(library, client, during_save):
    library.photo("A/a.jpg", size=(200, 100))
    library.scan()
    mid = library.id("a.jpg")
    client.post(f"/api/media/{mid}/trash")
    t = during_save(lambda: new_client().post("/api/media/batch_delete", json={"ids": [mid]}))
    client.post(f"/api/media/{mid}/edit", json={"rotate": 90})
    t[0].join()
    assert not library.path("A/a.jpg").exists() and not library.rows("SELECT 1 FROM media")


@pytest.mark.req("REQ-TRASH-003")
def test_a_photo_restored_while_the_trash_empties_itself_is_kept(library, client, monkeypatch):
    for n in "ab":
        library.photo(f"A/{n}.jpg", color=(ord(n), 1, 1))
    library.scan()
    a, b = library.id("a.jpg"), library.id("b.jpg")
    for m in (a, b):
        library.set(m, trashed_at=1.0)
    real, done = chitra._forget_media, []

    def forget(conn, mid):
        real(conn, mid)
        if not done:
            done.append(mid)
            other = b if mid == a else a
            conn.commit()
            assert client.post(f"/api/media/{other}/restore").status_code == 200
    monkeypatch.setattr(chitra, "_forget_media", forget)
    chitra.auto_purge_trash()
    left = b if done == [a] else a
    assert chitra.Path(library.row(left)["path"]).exists() and library.row(left)["trashed_at"] is None


@pytest.mark.req("REQ-SEC-001", "REQ-ORG-002")
def test_a_photo_is_never_moved_through_a_link_out_of_the_library(library, client, tmp_path):
    library.photo("A/a.jpg")
    library.scan()
    mid = library.id("a.jpg")
    (tmp_path / "outside").mkdir()
    library.path("B").symlink_to(tmp_path / "outside")
    r = client.post("/api/media/move", json={"ids": [mid], "album": "B"}).get_json()
    assert (r["moved"], r["skipped"]) == (0, 1) and library.path("A/a.jpg").exists()


@pytest.mark.req("REQ-UPLOAD-001")
def test_a_very_long_file_name_uploads(library, client, tmp_path):
    name = "x" * 236 + ".jpg"
    assert upload(client, tmp_path, name).get_json()["items"][0]["indexed"] is True


@pytest.mark.req("REQ-LOCK-010")
def test_locked_pictures_are_never_left_in_a_browser_cache(library, accounts):
    library.photo("A/a.jpg")
    library.photo("A/b.jpg", color=(1, 1, 1))
    library.scan()
    a, b = library.id("a.jpg"), library.id("b.jpg")
    assert accounts.ana.post("/api/media/lock", json={"ids": [a]}).status_code == 200
    accounts.unlock(accounts.ana)
    for what in ("thumb?v=0", "preview?v=0", "full"):
        r = accounts.ana.get(f"/api/media/{a}/{what}")
        assert r.status_code == 200 and "no-store" in r.headers["Cache-Control"] and "public" not in r.headers["Cache-Control"]
    assert "immutable" in accounts.ana.get(f"/api/media/{b}/thumb?v=0").headers["Cache-Control"]


@pytest.mark.req("REQ-SCAN-014", "REQ-LOCK-008")
def test_deleting_an_account_also_frees_its_locked_photos_that_are_away(library, accounts):
    library.photo("A/keep.jpg")
    p = library.photo("B/a.jpg", color=(9, 9, 9))
    library.scan()
    mid = library.id("a.jpg")
    assert accounts.ben.post("/api/media/lock", json={"ids": [mid]}).status_code == 200
    assert library.row(mid)["private_to"]
    p.parent.rename(library.path(".B"))
    library.scan()
    ben = [u["id"] for u in accounts.ana.get("/api/users").get_json() if u["name"] == "ben"][0]
    assert accounts.ana.delete(f"/api/users/{ben}").status_code == 200
    library.path(".B").rename(p.parent)
    library.scan()
    assert library.row(mid)["private_to"] is None        # else nobody could ever see it


@pytest.mark.req("REQ-SHARE-006")
@pytest.mark.parametrize("path", ["/s/SECRETTOKEN", "/s/SECRETTOKEN/file", "/s/a/SECRETTOKEN", "/s/a/SECRETTOKEN/thumb/0123456789abcdef"])
def test_share_links_are_not_written_to_the_log(library, client, monkeypatch, capsys, path):
    monkeypatch.setattr(chitra, "LOG_REQUESTS", True)
    client.get(path)
    out = capsys.readouterr().out
    assert "/s/" in out and "SECRETTOKEN" not in out


@pytest.mark.req("REQ-TRASH-004", "REQ-FACE-001")
def test_a_permanently_deleted_photo_is_forgotten_by_the_face_indexer_too(library, client):
    library.photo("A/a.jpg")
    library.scan()
    mid = library.id("a.jpg")
    library.execute("CREATE TABLE face_state (media_id TEXT PRIMARY KEY, processed_at REAL, n_faces INTEGER)")
    library.execute("INSERT INTO face_state VALUES (?, 1, 0)", (mid,))
    client.post(f"/api/media/{mid}/trash")
    client.post("/api/media/batch_delete", json={"ids": [mid]})
    assert library.rows("SELECT * FROM face_state") == []


def away_and_back(library, folder="A", between=lambda: None):
    """The folder is gone for one scan, then returns unchanged."""
    p, hidden = library.path(folder), library.path("." + folder)
    p.rename(hidden)
    library.scan()
    between()
    hidden.rename(p)
    library.scan()


def one_photo(library, rel="A/a.jpg", **kw):
    library.photo("Keep/keep.jpg", color=(3, 3, 3))
    library.photo(rel, **kw)
    library.scan()
    return library.id(rel.split("/")[-1])


@pytest.mark.req("REQ-SCAN-014", "REQ-TRASH-003")
def test_a_file_put_back_is_not_purged_at_once(library):
    mid = one_photo(library)
    library.set(mid, trashed_at=time.time() - 70 * 86400)
    away_and_back(library)
    chitra.auto_purge_trash()
    assert library.path("A/a.jpg").exists() and library.rows("SELECT 1 FROM media WHERE id = ?", (mid,))


@pytest.mark.req("REQ-SCAN-014", "REQ-TRASH-003")
def test_old_state_never_overrides_a_photo_uploaded_again(library, client):
    src = support.jpeg(library.root / "IMG_1.jpg", taken="2021:05:05 10:00:00", make="Canon", model="EOS")

    def send():
        with src.open("rb") as fh:
            return client.post("/api/upload", data={"file": (fh, "IMG_1.jpg")},
                               content_type="multipart/form-data").get_json()["items"][0]["id"]
    library.photo("Keep/keep.jpg", color=(3, 3, 3))
    library.scan()
    mid = send()
    path = chitra.Path(library.row(mid)["path"])
    library.set(mid, trashed_at=time.time() - 70 * 86400)
    path.unlink()
    library.scan()
    new = send()
    assert library.row(new)["path"] == str(path) and library.row(new)["trashed_at"] is None
    library.set(new, private_to=1)
    support.touch(path)
    library.scan()
    row = library.row(new)
    assert row["trashed_at"] is None and row["private_to"] == 1
    chitra.auto_purge_trash()
    assert path.exists()


@pytest.mark.req("REQ-SCAN-014", "REQ-LOCK-008")
@pytest.mark.parametrize("scanned", [True, False], ids=["after a scan", "before any scan"])
def test_an_upload_over_an_absent_locked_photos_path_does_not_unlock_it(library, client, scanned):
    """The disk is away; the phone sends another IMG_1.jpg to the same path;
    the disk returns with the locked one."""
    old = support.jpeg(library.root / "o" / "IMG_1.jpg", taken="2021:05:05 10:00:00", make="Canon", model="EOS")
    new = support.jpeg(library.root / "n" / "IMG_1.jpg", taken="2021:05:05 11:00:00", make="Canon", model="EOS",
                       color=(0, 0, 250), size=(99, 77))

    def send(p):
        with p.open("rb") as fh:
            return client.post("/api/upload", data={"file": (fh, "IMG_1.jpg")},
                               content_type="multipart/form-data").get_json()["items"][0]["id"]
    library.photo("Keep/keep.jpg", color=(3, 3, 3))
    library.scan()
    mid = send(old)
    path = chitra.Path(library.row(mid)["path"])
    library.set(mid, private_to=1)
    top = library.media / path.relative_to(library.media).parts[0]
    top.rename(library.root / "disk")
    if scanned:
        library.scan()
    other = send(new)
    assert library.row(other)["path"] == str(path) and library.row(other)["private_to"] is None
    shutil.rmtree(top)
    (library.root / "disk").rename(top)
    support.touch(path, 50)
    library.scan()
    rows = library.rows("SELECT private_to FROM media WHERE path = ?", (str(path),))
    assert [r["private_to"] for r in rows] == [1]


@pytest.mark.req("REQ-SCAN-014", "REQ-HASH-004")
@pytest.mark.parametrize("scheme", ["same", "changed"])
def test_a_hash_backfill_while_the_disk_is_away_does_not_lose_locks(library, monkeypatch, scheme):
    mid = one_photo(library)
    library.set(mid, private_to=1, content_hash=None if scheme == "same" else "old-scheme")
    library.execute("INSERT OR REPLACE INTO scan_state (key, value) VALUES ('hash_scheme', ?)",
                    (chitra.HASH_SCHEME if scheme == "same" else "v0",))
    monkeypatch.setattr(chitra, "_lower_priority", lambda: None)

    def backfill():
        with monkeypatch.context() as m:
            m.setattr(chitra.threading, "Thread",
                      lambda target, **k: type("T", (), {"start": lambda self: target()})())
            chitra.start_hash_backfill()
    if scheme == "same":
        library.path("A").rename(library.path(".A"))
        backfill()                                            # sees no file
        library.scan()
        library.path(".A").rename(library.path("A"))
        library.scan()
    else:
        away_and_back(library, between=backfill)
    assert library.row(mid)["private_to"] == 1


@pytest.mark.req("REQ-HASH-004")
def test_a_file_missing_during_one_backfill_is_hashed_by_the_next(library, monkeypatch):
    mid = one_photo(library)
    library.set(mid, content_hash="-")
    library.execute("INSERT OR REPLACE INTO scan_state (key, value) VALUES ('hash_scheme', ?)", (chitra.HASH_SCHEME,))
    monkeypatch.setattr(chitra, "_lower_priority", lambda: None)
    monkeypatch.setattr(chitra.threading, "Thread",
                        lambda target, **k: type("T", (), {"start": lambda self: target()})())
    chitra.start_hash_backfill()
    assert library.row(mid)["content_hash"] == chitra.quick_hash_file(library.path("A/a.jpg"))


@pytest.mark.req("REQ-SCAN-014", "REQ-SCAN-015", "REQ-LOCK-008")
@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs a file this user cannot read")
def test_a_locked_file_that_returns_unreadable_waits_until_it_can_be_read(library, listing, client):
    mid = one_photo(library)
    library.set(mid, private_to=1)
    p = library.path("A/a.jpg")
    away_and_back(library, between=lambda: library.path(".A/a.jpg").chmod(0))
    assert "a.jpg" not in listing(client)
    p.chmod(0o644)
    library.scan()
    assert library.row(mid)["private_to"] == 1


@pytest.mark.req("REQ-SCAN-014", "REQ-LOCK-001", "REQ-LOCK-002")
@pytest.mark.parametrize("kind", ["album", "folder"])
def test_locking_an_album_also_locks_its_photos_that_are_away(library, accounts, listing, kind):
    mid = one_photo(library)
    aid = accounts.ana.post("/api/user_albums", json={"name": "Trip", "media_ids": [mid]}).get_json()["album"]["id"]

    def lock():
        r = (accounts.ana.post(f"/api/user_albums/{aid}/lock") if kind == "album"
             else accounts.ana.post("/api/albums/lock", json={"album": "A"}))
        assert r.status_code == 200
    away_and_back(library, between=lock)
    assert "a.jpg" not in listing(accounts.kit) and library.row(mid)["private_to"]


@pytest.mark.req("REQ-SCAN-014", "REQ-LOCK-008")
def test_two_photos_that_vanished_from_one_path_are_both_remembered(library):
    first = one_photo(library, color=(200, 0, 0))
    library.set(first, private_to=1)
    p = library.path("A/a.jpg")
    kept = p.read_bytes()
    p.unlink()
    library.scan()
    library.photo("A/a.jpg", color=(0, 200, 0), size=(80, 60))
    library.scan()
    library.set(library.id("a.jpg"), private_to=None)
    p.unlink()
    library.scan()
    p.write_bytes(kept)
    library.scan()
    assert library.id("a.jpg") == first and library.row(first)["private_to"] == 1


@pytest.mark.req("REQ-SCAN-014", "REQ-LOCK-008")
def test_a_locked_photo_that_changed_while_away_stays_locked(library, client):
    mid = one_photo(library)
    library.set(mid, private_to=1)
    client.post(f"/api/media/{mid}/favorite")
    away_and_back(library, between=lambda: support.jpeg(library.path(".A/a.jpg"), size=(90, 50), color=(5, 5, 250)))
    row = library.row(library.id("a.jpg"))
    assert row["private_to"] == 1 and row["width"] == 90
    assert not library.rows("SELECT 1 FROM favorites WHERE media_id = ?", (row["id"],))


@pytest.mark.req("REQ-SCAN-009", "REQ-ORG-002")
def test_a_photo_indexed_and_moved_while_a_scan_runs_does_not_stop_the_scan(library, client, monkeypatch):
    library.photo("Keep/keep.jpg", color=(3, 3, 3))
    library.scan()
    library.photo("A/a.jpg", color=(100, 0, 0))
    library.photo("A/b.jpg", color=(0, 100, 0))
    a = library.path("A/a.jpg")
    real, done = chitra.extract_exif, []

    def exif(path, kind):
        out = real(path, kind)
        if path == a and not done:
            done.append(1)
            conn = library.connect()                          # indexed by an upload, then moved
            conn.execute("INSERT INTO media (id, path, name, kind, ext, size, mtime, album) VALUES (?,?,?,?,?,1,1,'B')",
                         (chitra.make_id(a), str(library.path("B/a.jpg")), "a.jpg", "photo", ".jpg"))
            conn.commit()
            conn.close()
            library.path("B").mkdir()
            a.rename(library.path("B/a.jpg"))
        return out
    monkeypatch.setattr(chitra, "extract_exif", exif)
    library.scan()
    assert library.id("b.jpg") and len(library.rows("SELECT 1 FROM media WHERE name = 'a.jpg'")) == 1


@pytest.mark.req("REQ-SCAN-014")
def test_old_state_never_overrides_a_copy_saved_again(library, client):
    """An edited copy that was locked and deleted on disk, then made again."""
    mid = one_photo(library)

    def copy():
        r = client.post(f"/api/media/{mid}/edit", json={"warmth": 0.5, "save_copy": True})
        return r.get_json()["id"]
    first = copy()
    path = chitra.Path(library.row(first)["path"])
    library.set(first, private_to=1)
    path.unlink()
    library.scan()
    again = copy()
    assert library.row(again)["path"] == str(path)
    support.touch(path)
    library.scan()
    assert library.row(again)["private_to"] is None


@pytest.mark.req("REQ-ORG-001", "REQ-ORG-002", "REQ-LOCK-008")
@pytest.mark.parametrize("how", ["move", "organize"])
def test_a_locked_photo_moved_onto_a_vanished_photos_path_stays_locked(library, accounts, how):
    taken = "2021:05:05 10:00:00"
    library.photo("uploads/a.jpg", color=(200, 0, 0), taken=taken, make="Canon", model="EOS")
    library.photo("Keep/keep.jpg", color=(3, 3, 3))
    library.scan()
    mid = library.id("a.jpg")
    assert accounts.ana.post("/api/media/lock", json={"ids": [mid]}).status_code == 200
    accounts.unlock(accounts.ana)
    owner = library.row(mid)["private_to"]
    sub = chitra.organized_dir("Canon", "EOS", library.row(mid)["taken_at"])
    target = library.path(f"{sub}/a.jpg")
    support.jpeg(target, color=(0, 200, 0))
    library.scan()
    target.unlink()                                          # not scanned since
    if how == "move":
        r = accounts.ana.post("/api/media/move", json={"ids": [mid], "album": sub.split("/")[0]})
        assert r.status_code == 200 and r.get_json()["moved"] == 1
    else:
        chitra.organize_uploads()
        assert chitra._organize_state["moved"] == 1
    library.scan()
    row = library.row(mid)
    assert owner and row["private_to"] == owner and chitra.Path(row["path"]).exists() and row["album"] != "uploads"
    assert len(library.rows("SELECT 1 FROM media")) == 2


@pytest.mark.req("REQ-ORG-002", "REQ-LOCK-008")
def test_a_move_that_cannot_be_recorded_puts_the_file_back(library, client):
    mid = one_photo(library)
    library.execute("CREATE TRIGGER no_move BEFORE UPDATE OF path ON media BEGIN SELECT RAISE(ABORT, 'no'); END")
    r = client.post("/api/media/move", json={"ids": [mid], "album": "B"}).get_json()
    assert (r["moved"], r["skipped"]) == (0, 1)
    assert library.path("A/a.jpg").exists() and not list(library.path("B").rglob("*.jpg"))


@pytest.mark.req("REQ-UPLOAD-001", "REQ-SCAN-009")
def test_a_scan_between_storing_and_indexing_an_upload(library, client, tmp_path, monkeypatch):
    real, t = chitra.free_id, []

    def free_id(conn, path, *a):
        mid = real(conn, path, *a)
        if not t:
            t.append(threading.Thread(target=chitra.scan_once))
            t[0].start()
            t[0].join(1)                                     # done, or waiting for the upload
        return mid
    monkeypatch.setattr(chitra, "free_id", free_id)
    assert upload(client, tmp_path).status_code == 200
    t[0].join()
    assert len(library.rows("SELECT 1 FROM media")) == 1


@pytest.mark.req("REQ-SCAN-008", "REQ-UPLOAD-001")
def test_a_scan_does_not_drop_what_was_stored_behind_its_back(library, monkeypatch):
    mid = one_photo(library)
    library.path("A/a.jpg").unlink()
    real = os.walk

    def walk(*a, **kw):
        yield from real(*a, **kw)
        p = library.photo("A/a.jpg", color=(0, 0, 222))       # stored and indexed after the walk passed
        library.set(mid, mtime=p.stat().st_mtime + 5)
    monkeypatch.setattr(chitra.os, "walk", walk)
    library.scan()
    assert library.rows("SELECT 1 FROM media WHERE id = ?", (mid,))


@pytest.mark.req("REQ-SCAN-014", "REQ-LOCK-001")
def test_an_album_locked_and_deleted_while_a_photo_is_away(library, accounts):
    mid = one_photo(library)
    aid = accounts.ana.post("/api/user_albums", json={"name": "Trip", "media_ids": [mid]}).get_json()["album"]["id"]

    def between():
        assert accounts.ana.post(f"/api/user_albums/{aid}/lock").status_code == 200
        accounts.unlock(accounts.ana)
        assert accounts.ana.delete(f"/api/user_albums/{aid}").status_code == 200
    away_and_back(library, between=between)
    assert library.row(mid)["private_to"]


@pytest.mark.req("REQ-SCAN-014", "REQ-LOCK-001")
def test_locking_the_root_folder_also_locks_its_photos_that_are_away(library, accounts):
    mid = one_photo(library, rel="a.jpg")
    p = library.path("a.jpg")
    p.rename(library.path(".a.jpg"))
    library.scan()
    assert accounts.ana.post("/api/albums/lock", json={"album": "_root"}).status_code == 200
    library.path(".a.jpg").rename(p)
    library.scan()
    assert library.row(mid)["private_to"]


@pytest.mark.req("REQ-SCAN-014", "REQ-SHARE-001")
def test_a_returning_photo_keeps_the_live_rows_link_and_archive_flag(library):
    mid = one_photo(library)
    p = library.path("A/a.jpg")
    first = p.read_bytes()
    p.unlink()
    library.scan()
    library.photo("A/a.jpg", color=(0, 0, 222), size=(80, 60))
    library.scan()
    live = library.id("a.jpg")
    assert live != mid
    library.set(live, share_token="tok", archived=1)
    p.write_bytes(first)
    support.touch(p)
    library.scan()
    assert (library.row(live)["share_token"], library.row(live)["archived"]) == ("tok", 1)


@pytest.mark.req("REQ-EDIT-001", "REQ-SCAN-014")
def test_a_copy_saved_onto_a_vanished_copys_path_is_not_in_the_trash(library, client):
    mid = one_photo(library)

    def copy(w):
        return client.post(f"/api/media/{mid}/edit", json={"warmth": w, "save_copy": True}).get_json()["id"]
    first = copy(0.5)
    path = chitra.Path(library.row(first)["path"])
    library.set(first, trashed_at=5.0)
    path.unlink()
    again = copy(-0.5)
    assert library.row(again)["path"] == str(path) and library.row(again)["trashed_at"] is None


@pytest.mark.req("REQ-ORG-001", "REQ-LOCK-008")
def test_organising_uses_the_library_as_it_is_once_it_may_start(library, accounts):
    """It waits for a move; the freed path is then taken by another upload."""
    library.photo("uploads/a.jpg", color=(200, 0, 0), taken="2021:05:05 10:00:00", make="Canon", model="EOS")
    library.scan()
    mid = library.id("a.jpg")
    assert accounts.ana.post("/api/media/lock", json={"ids": [mid]}).status_code == 200
    kept = library.path("uploads/a.jpg").read_bytes()
    with chitra._scan_lock:
        t = threading.Thread(target=chitra.organize_uploads)
        t.start()
        t.join(0.5)
        library.path("B").mkdir()
        library.path("uploads/a.jpg").rename(library.path("B/a.jpg"))
        library.set(mid, path=str(library.path("B/a.jpg")), album="B")
        library.photo("uploads/a.jpg", color=(0, 0, 200))
    t.join(10)
    library.scan()
    row = library.row(mid)
    assert row["private_to"] and chitra.Path(row["path"]).read_bytes() == kept


@pytest.mark.req("REQ-SCAN-008", "REQ-ORG-002")
def test_a_photo_moved_away_and_back_during_a_scan_stays_indexed(library, monkeypatch):
    mid = one_photo(library)
    p, hidden = library.path("A/a.jpg"), library.path("A/.a.jpg")
    real = os.walk
    p.rename(hidden)

    def walk(*a, **kw):
        yield from real(*a, **kw)
        hidden.rename(p)
    monkeypatch.setattr(chitra.os, "walk", walk)
    library.scan()
    assert library.rows("SELECT 1 FROM media WHERE id = ?", (mid,))
