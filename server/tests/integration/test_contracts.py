"""API contracts: the JSON the web, Android and iOS clients decode.

Every endpoint a client uses is called against a rich library, and the
response's *shape* (keys, JSON types, which fields can be null) is compared
with the fixture recorded in contracts/<name>.json at the repo root. The
Android (JVM) and iOS (XCTest) suites decode the same fixtures with their own
models, so a server change that would break a client fails here, and a client
model that cannot read what the server sends fails there.

    UPDATE_CONTRACTS=1 .venv/bin/python -m pytest tests/integration/test_contracts.py

re-records the fixtures; review the diff before committing it.
"""
from __future__ import annotations

import io
import json
import os
import time
from pathlib import Path

import numpy as np
import pytest

import app as chitra
import face_indexer
import support

CONTRACTS = support.repo_root() / "contracts"
UPDATE = os.environ.get("UPDATE_CONTRACTS") == "1"


# ---------- shapes ----------

def _type(v) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "list"
    return "object"


def shape(v):
    """{"types": {...}, "keys": {k: shape}, "optional": {...}, "items": shape}"""
    s = {"types": {_type(v)}}
    if isinstance(v, dict):
        s["keys"] = {k: shape(x) for k, x in v.items()}
        s["optional"] = set()
    elif isinstance(v, list):
        s["items"] = merge([shape(x) for x in v]) if v else None
    return s


def merge(shapes):
    out = {"types": set()}
    for s in shapes:
        out["types"] |= s["types"]
        if "keys" in s:
            if "keys" not in out:
                out["keys"], out["optional"] = dict(s["keys"]), set(s.get("optional", set()))
            else:
                for k in set(out["keys"]) | set(s["keys"]):
                    if k in out["keys"] and k in s["keys"]:
                        out["keys"][k] = merge([out["keys"][k], s["keys"][k]])
                    else:
                        out["optional"].add(k)
                        out["keys"].setdefault(k, s["keys"].get(k))
        if "items" in s and s["items"] is not None:
            out["items"] = merge([out["items"], s["items"]]) if out.get("items") else s["items"]
        elif "items" in s:
            out.setdefault("items", None)
    return out


def incompatibilities(recorded, current, path="$") -> list[str]:
    """What in `current` a client built against `recorded` could not read."""
    problems = []
    extra = current["types"] - recorded["types"]
    if extra:
        problems.append(f"{path}: now {sorted(current['types'])}, contract says {sorted(recorded['types'])}")
    if "keys" in recorded and "keys" in current:
        for k, rs in recorded["keys"].items():
            if k not in current["keys"]:
                if k not in recorded.get("optional", set()):
                    problems.append(f"{path}.{k}: missing (the contract always has it)")
                continue
            problems += incompatibilities(rs, current["keys"][k], f"{path}.{k}")
        for k in current["keys"]:
            if k not in recorded["keys"]:
                problems.append(f"{path}.{k}: new field, not in the contract (re-record with UPDATE_CONTRACTS=1)")
    if recorded.get("items") and current.get("items"):
        problems += incompatibilities(recorded["items"], current["items"], f"{path}[]")
    return problems


PLACEHOLDER_TOKEN = "t" * 43


def scrub(v):
    """Fixtures are committed: no session tokens (even throwaway ones) and no
    machine paths. Shapes compare types, so placeholders lose nothing."""
    if isinstance(v, list):
        return [scrub(x) for x in v]
    if not isinstance(v, dict):
        return v
    out = {}
    for k, x in v.items():
        if k in ("token", "share_token") and isinstance(x, str):
            x = PLACEHOLDER_TOKEN
        elif k == "url" and isinstance(x, str) and x.startswith("/s/"):
            x = x.rsplit("/", 1)[0] + "/" + PLACEHOLDER_TOKEN
        elif k == "media_root" and isinstance(x, str):
            x = "/photos"
        elif k == "path" and isinstance(x, str):
            x = "/photos/" + Path(x).name
        out[k] = scrub(x)
    return out


def check(name: str, value) -> None:
    path = CONTRACTS / f"{name}.json"
    if UPDATE or not path.exists():
        CONTRACTS.mkdir(exist_ok=True)
        path.write_text(json.dumps(scrub(value), indent=1, sort_keys=True, ensure_ascii=False) + "\n")
        if not UPDATE:
            pytest.fail(f"recorded new contract {path.name}; commit it")
        return
    recorded = json.loads(path.read_text())
    problems = incompatibilities(shape(recorded), shape(value))
    assert not problems, f"{name}:\n  " + "\n  ".join(problems)


# ---------- the library every contract is recorded against ----------

@pytest.fixture
def world(library, monkeypatch):
    now = time.localtime()
    last_year_today = time.mktime((now.tm_year - 1, now.tm_mon, now.tm_mday, 12, 0, 0, 0, 0, -1))
    library.photo("Pixel 8/2024/06-Jun/beach.jpg", size=(96, 64), taken="2024:06:15 10:00:00", make="Google",
                  model="Pixel 8", gps=(12.9716, 77.5946), exposure={33437: 1.8, 34855: 100})
    library.photo("Scans/undated.jpg")
    library.photo("Scans/trashed.jpg")
    library.photo("Scans/archived.jpg")
    library.photo("Scans/memory.jpg")
    support.heic(library.path("iPhone/snow.heic"), taken="2022:01:05 09:00:00", make="Apple", model="iPhone 13")
    library.video("Pixel 8/2024/06-Jun/waves.mp4", size="160x120", creation_time="2024-06-15T11:00:00Z")
    support.corrupt(library.path("Scans/broken.mp4"))
    library.photo("uploads/2026-01-01/IMG_0001.jpg")
    library.scan()
    ids = {n: library.id(n) for n in ("beach.jpg", "undated.jpg", "trashed.jpg", "archived.jpg", "memory.jpg",
                                     "snow.heic", "waves.mp4", "broken.mp4", "IMG_0001.jpg")}
    library.set(ids["undated.jpg"], taken_at=None)
    library.set(ids["trashed.jpg"], trashed_at=time.time())
    library.set(ids["archived.jpg"], archived=1)
    library.set(ids["memory.jpg"], taken_at=last_year_today)
    library.set(ids["IMG_0001.jpg"], uploaded=1, source_device="Galaxy Z Fold6", source_folder="Camera")
    with library.connect() as c:
        face_indexer.ensure_schema(c)
    e = np.eye(4, dtype=np.float32)
    library.execute("INSERT INTO faces (id, media_id, bbox, score, embedding, cluster_id) VALUES "
                    "(1, ?, '1,1,40,40', 0.9, ?, 1), (2, ?, '2,2,30,30', 0.8, ?, 2)",
                    (ids["beach.jpg"], e[0].tobytes(), ids["memory.jpg"], e[1].tobytes()))
    library.execute("INSERT INTO clusters (id, name, count, rep_face_id) VALUES (1, 'Ana', 1, 1), (2, NULL, 1, 2)")
    library.execute("INSERT INTO face_state (media_id, processed_at, n_faces) VALUES (?, 1, 1)", (ids["beach.jpg"],))
    library.execute("ALTER TABLE media ADD COLUMN clip_embedding BLOB")
    support.install_fake_clip(chitra, monkeypatch, [ids["beach.jpg"], ids["memory.jpg"], ids["snow.heic"]],
                              np.eye(3, 4) + 0.01, vectors={"sea": [1, 0, 0, 0]})
    monkeypatch.setattr(chitra, "_place_for", lambda lat, lng: "Bengaluru, Karnataka, IN")
    # /api/rescan's scan runs inline here: a background thread could outlive
    # this test and scan the next test's library.
    monkeypatch.setattr(chitra, "start_background_scan", chitra.scan_once)
    return ids


def ok(r, status=200):
    assert r.status_code == status, (r.status_code, r.data[:300])
    return r.get_json()


# ---------- the contracts ----------

@pytest.mark.req("REQ-HEALTH-001", "REQ-AUTH-001", "REQ-FEED-007", "REQ-IOS-016")
def test_open_server_contracts(client, world):
    check("health", ok(client.get("/api/health")))
    check("auth_state_open", ok(client.get("/api/auth/state")))
    check("media_page", ok(client.get("/api/media?per_page=80")))
    check("media_page_dated", ok(client.get("/api/media?per_page=80&dated=1")))
    check("media_page_uploads", ok(client.get("/api/media?album=uploads&sort=added")))
    check("media_page_empty", ok(client.get("/api/media?q=nothing-matches")))
    check("media_detail_photo", ok(client.get(f"/api/media/{world['beach.jpg']}")))
    check("media_detail_video", ok(client.get(f"/api/media/{world['waves.mp4']}")))
    check("media_detail_broken_video", ok(client.get(f"/api/media/{world['broken.mp4']}")))
    check("albums", ok(client.get("/api/albums")))
    check("timeline", ok(client.get("/api/timeline")))
    check("memories", ok(client.get("/api/memories")))
    check("search_semantic", ok(client.get("/api/search_semantic?q=sea&top_k=2")))
    check("clusters", ok(client.get("/api/clusters")))
    check("cluster_media", ok(client.get("/api/clusters/1/media")))
    check("faces_status", ok(client.get("/api/faces/status")))
    check("locations", ok(client.get("/api/locations")))
    check("media_near", ok(client.get("/api/media_near?lat=12.97&lng=77.59&radius_km=5")))
    check("cameras", ok(client.get("/api/cameras")))
    check("rescan", ok(client.post("/api/rescan")))
    check("favorite", ok(client.post(f"/api/media/{world['beach.jpg']}/favorite")))
    check("trash", ok(client.post(f"/api/media/{world['undated.jpg']}/trash")))
    check("restore", ok(client.post(f"/api/media/{world['undated.jpg']}/restore")))
    check("archive", ok(client.post(f"/api/media/{world['undated.jpg']}/archive")))
    check("batch_count", ok(client.post("/api/media/batch_trash", json={"ids": [world["undated.jpg"]]})))
    check("rotate", ok(client.post(f"/api/media/{world['beach.jpg']}/rotate?degrees=90")))
    check("edit", ok(client.post(f"/api/media/{world['beach.jpg']}/edit", json={"brightness": 1.1})))
    check("share", ok(client.post(f"/api/media/{world['beach.jpg']}/share")))
    check("move", ok(client.post("/api/media/move", json={"ids": [world["snow.heic"]], "album": "Winter"})))
    pid = ok(client.post("/api/persons", json={"name": "Ravi"}))
    check("person", pid)
    ok(client.post(f"/api/persons/{pid['id']}/tag/{world['beach.jpg']}"))
    check("persons", ok(client.get("/api/persons")))
    check("person_media", ok(client.get(f"/api/persons/{pid['id']}/media")))
    check("cluster_name_conflict", ok(client.post("/api/clusters/2/name", json={"name": "ana"}), 409))
    check("cluster_merge", ok(client.post("/api/clusters/2/merge", json={"into": 1})))
    a = ok(client.post("/api/user_albums", json={"name": "Trip", "media_ids": [world["beach.jpg"]]}))
    check("user_album_create", a)
    aid = a["album"]["id"]
    check("user_album_items_add", ok(client.post(f"/api/user_albums/{aid}/items", json={"ids": [world["waves.mp4"]]})))
    check("user_album_media", ok(client.get(f"/api/user_albums/{aid}/media")))
    check("user_album_share", ok(client.post(f"/api/user_albums/{aid}/share")))
    check("user_albums_contains", ok(client.get("/api/user_albums", query_string={"media_id": world["beach.jpg"]})))
    check("user_album_items_remove", ok(client.delete(f"/api/user_albums/{aid}/items", json={"ids": [world["waves.mp4"]]})))
    data = {"file": [(io.BytesIO(support.jpeg_bytes(color=(7, 7, 7))), "new.jpg"),
                     (io.BytesIO(b"text"), "notes.txt")], "device": "Pixel 8", "folder": "Camera"}
    up = ok(client.post("/api/upload", data=data, content_type="multipart/form-data"))
    dup = ok(client.post("/api/upload", data={"file": (io.BytesIO(support.jpeg_bytes(color=(7, 7, 7))), "again.jpg")},
                         content_type="multipart/form-data"))
    check("upload", {**up, "items": up["items"] + dup["items"]})
    check("upload_check", ok(client.post("/api/upload/check", json={"files": [
        {"name": "new.jpg", "size": 1}, {"name": "IMG_0001.jpg", "size": library_size(world, client)}]})))


def library_size(world, client):
    return ok(client.get(f"/api/media/{world['IMG_0001.jpg']}"))["size"]


@pytest.mark.req("REQ-AUTH-002", "REQ-AUTH-003", "REQ-AUTH-005", "REQ-AUTH-008", "REQ-LOCK-001", "REQ-IOS-016")
def test_account_and_locked_folder_contracts(accounts, world):
    ana, kit, anon = accounts.ana, accounts.kit, accounts.anon
    check("login_required", ok(anon.get("/api/media"), 401))
    check("login", ok(accounts.anon.post("/api/login", json={"name": "ana", "password": "ana-pass", "device": "ios"})))
    check("login_wrong", ok(anon.post("/api/login", json={"name": "ana", "password": "nope"}), 401))
    check("auth_state_admin", ok(ana.get("/api/auth/state")))
    check("auth_state_member", ok(kit.get("/api/auth/state")))
    check("users", ok(ana.get("/api/users")))
    check("create_user", ok(ana.post("/api/users", json={"name": "zed", "password": "zed-pass", "role": "member"})))
    check("member_forbidden", ok(kit.post(f"/api/media/{world['beach.jpg']}/trash"), 403))
    check("lock_media", ok(ana.post("/api/media/lock", json={"ids": [world["beach.jpg"]]})))
    aid = ok(ana.post("/api/user_albums", json={"name": "Private", "media_ids": [world["memory.jpg"]]}))["album"]["id"]
    check("ok", ok(ana.post(f"/api/user_albums/{aid}/lock")))
    check("user_albums_sealed", ok(ana.get("/api/user_albums")))
    check("folder_lock", ok(ana.post("/api/albums/lock", json={"album": "uploads", "folder": "Camera"})))
    check("locked_unlock", ok(ana.post("/api/locked/unlock", json={"password": "ana-pass"})))
    check("media_page_locked", ok(ana.get("/api/media?locked=1")))
    check("user_albums_unsealed", ok(ana.get("/api/user_albums")))
    check("unlock_media", ok(ana.post("/api/media/unlock", json={"ids": [world["beach.jpg"]]})))
    check("password_changed", ok(kit.post("/api/users/me/password", json={"old": "kit-pass", "new": "kit-pass2"})))
    check("logout", ok(kit.post("/api/logout")))


VIEWER_FIELDS = {"id", "name", "kind", "ext", "edit_version", "favorite", "archived", "trashed_at"}


@pytest.mark.req("REQ-FEED-007", "REQ-AND-007", "REQ-IOS-004")
def test_every_list_a_viewer_opens_carries_the_state_it_toggles(client, world):
    """The phone viewers show favourite/archive from the item they were given
    and toggle on tap: an item without those fields shows as not favourite,
    and the tap then un-favourites it."""
    client.post(f"/api/media/{world['beach.jpg']}/favorite")
    aid = ok(client.post("/api/user_albums", json={"name": "t", "media_ids": [world["beach.jpg"]]}))["album"]["id"]
    pid = ok(client.post("/api/persons", json={"name": "P"}))["id"]
    client.post(f"/api/persons/{pid}/tag/{world['beach.jpg']}")
    lists = {
        "media": ok(client.get("/api/media"))["items"],
        "user_album_media": ok(client.get(f"/api/user_albums/{aid}/media")),
        "cluster_media": ok(client.get("/api/clusters/1/media")),
        "person_media": ok(client.get(f"/api/persons/{pid}/media")),
        "memories": [i for g in ok(client.get("/api/memories"))["groups"] for i in g["items"]],
        "search_semantic": ok(client.get("/api/search_semantic?q=sea&top_k=2"))["items"],
    }
    problems = {name: sorted(VIEWER_FIELDS - set(items[0])) for name, items in lists.items()
                if items and not VIEWER_FIELDS <= set(items[0])}
    assert problems == {}, f"lists missing viewer state: {problems}"
    beach = [i for i in lists["cluster_media"] if i["id"] == world["beach.jpg"]]
    assert beach and beach[0]["favorite"] == 1
