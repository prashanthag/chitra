"""Files a real library accumulates (found by exploratory testing): names
with control characters, damaged files, and links out of the library."""
import os

import pytest

import support


@pytest.mark.req("REQ-VIDEO-001", "REQ-SHARE-001")
@pytest.mark.parametrize("name", ["new\nline.jpg", "carriage\rreturn.jpg", "tab\tand\x7fdel.jpg"])
def test_a_name_with_control_characters_is_served(library, client, name):
    library.photo(f"Odd/{name}")
    library.scan()
    mid = library.id(name)
    r = client.get(f"/api/media/{mid}/full")
    assert r.status_code == 200 and r.data[:2] == b"\xff\xd8"
    assert not any(c in r.headers.get("Content-Disposition", "") for c in "\r\n\t\x7f")
    assert "filename=" in r.headers["Content-Disposition"]
    assert name.replace("\n", "_").replace("\r", "_").replace("\t", "_").replace("\x7f", "_") \
        in r.headers["Content-Disposition"]
    token = client.post(f"/api/media/{mid}/share").get_json()["token"]
    r = client.get(f"/s/{token}/file")
    assert r.status_code == 200 and r.data[:2] == b"\xff\xd8"


@pytest.mark.req("REQ-VIDEO-005", "REQ-HTTP-002", "REQ-SHARE-001")
@pytest.mark.parametrize("content", [b"", b"not an image at all", support.jpeg_bytes(size=(200, 150))[:300]],
                         ids=["empty", "text", "truncated"])
def test_a_damaged_photo_asked_as_jpeg_is_refused_not_a_crash(library, client, content):
    library.path("Odd").mkdir(parents=True)
    library.path("Odd/damaged.heic").write_bytes(content)
    library.scan()
    mid = library.id("damaged.heic")
    r = client.get(f"/api/media/{mid}/full?as=jpeg")
    assert r.status_code == 422 and b"damaged" in r.data
    token = client.post(f"/api/media/{mid}/share").get_json()["token"]
    r = client.get(f"/s/{token}/file")
    assert r.status_code == 422 and b"damaged" in r.data


@pytest.mark.req("REQ-SEC-001", "REQ-SCAN-002")
def test_a_link_out_of_the_library_is_never_indexed_or_served(library, client, tmp_path):
    outside = support.jpeg(tmp_path / "outside" / "secret.jpg", color=(1, 2, 3))
    library.photo("A/a.jpg")
    library.path("Links").mkdir()
    os.symlink(outside, library.path("Links/escape.jpg"))
    os.symlink("/etc/hostname", library.path("Links/hostname.jpg"))
    os.symlink(library.path("A/a.jpg"), library.path("Links/inside.jpg"))    # stays in the library
    library.scan()
    names = {r["name"] for r in library.rows("SELECT name FROM media")}
    assert names == {"a.jpg", "inside.jpg"}
    assert client.get(f"/api/media/{library.id('inside.jpg')}/full").status_code == 200


@pytest.mark.req("REQ-SEC-001", "REQ-SHARE-001")
def test_a_file_swapped_for_a_link_out_of_the_library_is_not_served(library, client, tmp_path):
    outside = support.jpeg(tmp_path / "outside" / "secret.jpg", color=(1, 2, 3))
    photo = library.photo("A/b.jpg")
    library.scan()
    mid = library.id("b.jpg")
    token = client.post(f"/api/media/{mid}/share").get_json()["token"]
    photo.unlink()
    os.symlink(outside, photo)                   # replaced after the scan
    assert client.get(f"/api/media/{mid}/full").status_code == 404
    assert client.get(f"/s/{token}/file").status_code == 404
    library.scan()
    assert not library.rows("SELECT 1 FROM media WHERE id = ?", (mid,))


@pytest.mark.req("REQ-VIDEO-001")
def test_a_video_named_with_a_line_break_is_served(library, client):
    library.video("Odd/clip\nnight.mp4")
    library.scan()
    r = client.get(f"/api/media/{library.id('clip' + chr(10) + 'night.mp4')}/full")
    assert r.status_code == 200 and "clip_night.mp4" in r.headers["Content-Disposition"]


@pytest.mark.req("REQ-VIDEO-005")
def test_a_photo_with_transparency_opens_as_jpeg(library, client):
    from PIL import Image
    library.path("Odd").mkdir(parents=True)
    Image.new("RGBA", (40, 30), (0, 0, 255, 90)).save(library.path("Odd/alpha.png"))
    library.scan()
    r = client.get(f"/api/media/{library.id('alpha.png')}/full?as=jpeg")
    assert r.status_code == 200 and r.data[:2] == b"\xff\xd8"
