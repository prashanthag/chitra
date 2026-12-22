"""An id comes from its path, and clients cache renditions for a year under
?v=<edit_version>: whatever takes a path over must never reuse a version."""
from __future__ import annotations

import pytest

import support


@pytest.fixture
def photo(library):
    p = library.photo("A/a.jpg", size=(200, 100))
    library.scan()
    return library.id("a.jpg"), p


@pytest.mark.req("REQ-EDIT-001")
@pytest.mark.parametrize("body", [{"warmth": 2}, {"warmth": "hot"}, {"vignette": -1}, {"portrait_blur": 3},
                                  {"rotate": 45}, {"rotate": "x"}, {"crop_norm": [0, 0, 1]},
                                  {"crop_norm": [0.5, 0, 0.5, 1]}, {"crop_norm": [2, 2, 3, 3]},
                                  {"warmth": 10 ** 400}])
def test_a_bad_edit_setting_is_refused_and_leaves_the_photo_alone(client, library, photo, body):
    mid, p = photo
    before = p.read_bytes()
    assert client.post(f"/api/media/{mid}/edit", json=body).status_code == 400
    assert p.read_bytes() == before and library.row(mid)["edit_version"] == 0


@pytest.mark.req("REQ-EDIT-001")
def test_a_copy_saved_at_a_deleted_copys_path_gets_a_new_version(client, library, photo):
    mid, _ = photo
    first = client.post(f"/api/media/{mid}/edit", json={"warmth": 0.5, "save_copy": True}).get_json()
    client.post("/api/media/batch_trash", json={"ids": [first["id"]]})
    assert client.post("/api/media/batch_delete", json={"ids": [first["id"]]}).get_json()["count"] == 1
    second = client.post(f"/api/media/{mid}/edit", json={"warmth": -0.5, "save_copy": True}).get_json()
    assert second["id"] == first["id"] and second["edit_version"] > first["edit_version"]


@pytest.mark.req("REQ-UPLOAD-001")
def test_an_upload_at_a_vanished_files_path_gets_a_new_version(client, library, tmp_path):
    def send(color):
        with open(support.jpeg(tmp_path / "up.jpg", color=color), "rb") as fh:
            r = client.post("/api/upload", data={"file": (fh, "up.jpg")}, content_type="multipart/form-data")
        return r.get_json()["items"][0]["id"]
    first = send((200, 0, 0))
    was = library.row(first)
    library.path(was["path"]).unlink()                 # gone from the disk, not scanned since
    second = send((0, 0, 200))
    now = library.row(second)
    assert now["path"] == was["path"]
    # Never the same picture address: another id, or a later version of it.
    assert second != first or now["edit_version"] > was["edit_version"]
