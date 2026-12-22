"""Editing and rotating photos in place."""
import io

import pytest
from PIL import Image

import app as chitra
import support


def on_screen(path):
    """What a viewer shows: the pixels with the EXIF orientation applied."""
    from PIL import ImageOps
    with Image.open(path) as im:
        return ImageOps.exif_transpose(im).size


@pytest.fixture
def photo(library):
    p = library.photo("A/p.jpg", size=(200, 100), make="Canon", model="Canon R6", taken="2020:01:02 03:04:05",
                      gps=(12.5, 77.5))
    library.scan()
    return library.id("p.jpg"), p


@pytest.mark.req("REQ-EDIT-001")
def test_edit_rewrites_file_bumps_version_and_invalidates(client, library, photo):
    mid, p = photo
    client.get(f"/api/media/{mid}/thumb")
    before = p.read_bytes()
    r = client.post(f"/api/media/{mid}/edit", json={"brightness": 1.4, "contrast": 1.2, "saturation": 0.5,
                                                   "sharpness": 1.5, "auto_enhance": True}).get_json()
    assert r == {"ok": True, "width": 200, "height": 100, "edit_version": 1, "has_original": True}
    assert p.read_bytes() != before
    assert list(chitra.THUMB_DIR.glob(f"{mid}*")) == []
    row = library.row(mid)
    assert (row["edit_version"], row["mtime"]) == (1, p.stat().st_mtime)


@pytest.mark.req("REQ-EDIT-001")
def test_crop(client, library, photo):
    mid, p = photo
    r = client.post(f"/api/media/{mid}/edit", json={"crop": [10, 20, 110, 70]}).get_json()
    assert (r["width"], r["height"]) == (100, 50) and Image.open(p).size == (100, 50)
    assert library.row(mid)["width"] == 100


@pytest.mark.req("REQ-EDIT-001")
def test_neutral_edit_changes_nothing_visible(client, photo):
    mid, p = photo
    r = client.post(f"/api/media/{mid}/edit", json={"brightness": 1.0}).get_json()
    assert (r["width"], r["height"]) == (200, 100)


@pytest.mark.req("REQ-EDIT-002")
def test_edited_portrait_photo_stays_upright(client, library):
    p = library.photo("A/phone.jpg", size=(200, 100), orientation=6)      # shown as 100 x 200
    library.scan()
    mid = library.id("phone.jpg")
    assert on_screen(p) == (100, 200)
    client.post(f"/api/media/{mid}/edit", json={"brightness": 1.2})
    assert on_screen(p) == (100, 200)


@pytest.mark.req("REQ-EDIT-002", "REQ-EDIT-003")
def test_rotated_portrait_photo_turns_exactly_once(client, library):
    p = library.photo("A/phone.jpg", size=(200, 100), orientation=6)
    library.scan()
    client.post(f"/api/media/{library.id('phone.jpg')}/rotate?degrees=90")
    assert on_screen(p) == (200, 100)


@pytest.mark.req("REQ-EDIT-005")
def test_edits_and_rotations_keep_exif(client, library, photo):
    mid, p = photo
    client.post(f"/api/media/{mid}/edit", json={"contrast": 1.3})
    client.post(f"/api/media/{mid}/rotate", json={"degrees": 180})
    ex = chitra.extract_exif(p, "photo")
    assert (ex["make"], ex["model"]) == ("Canon", "Canon R6")
    assert ex["taken_at"] == chitra.parse_exif_datetime("2020:01:02 03:04:05")
    assert ex["lat"] == pytest.approx(12.5, abs=1e-3)


@pytest.mark.req("REQ-EDIT-004", "REQ-HTTP-002")
@pytest.mark.parametrize("body", [
    {"brightness": "bright"}, {"contrast": [1]}, {"crop": [0, 0]}, {"crop": [50, 50, 10, 10]},
    {"crop": ["a", "b", "c", "d"]}, {"crop": [0, 0, 0, 0]},
])
def test_invalid_edit_is_a_client_error_and_leaves_the_file(client, photo, body):
    mid, p = photo
    before = p.read_bytes()
    assert client.post(f"/api/media/{mid}/edit", json=body).status_code == 400
    assert p.read_bytes() == before


@pytest.mark.req("REQ-EDIT-003")
@pytest.mark.parametrize("how, size", [("?degrees=90", (100, 200)), ("?degrees=-90", (100, 200)),
                                       ("?degrees=180", (200, 100)), ("?degrees=270", (100, 200)), ("", (100, 200))])
def test_rotate(client, library, photo, how, size):
    mid, p = photo
    body = {} if how else {"degrees": 90}
    r = client.post(f"/api/media/{mid}/rotate{how}", json=body).get_json()
    assert (r["width"], r["height"]) == size == Image.open(p).size
    assert r["edit_version"] == 1


@pytest.mark.req("REQ-EDIT-003")
def test_rotate_direction_is_clockwise(client, library):
    p = library.path("A/marker.jpg")
    p.parent.mkdir(parents=True)
    im = Image.new("RGB", (40, 20), (0, 0, 0))
    for x in range(10):
        for y in range(10):
            im.putpixel((x, y), (255, 0, 0))            # red block top-left
    im.save(p, quality=100)
    library.scan()
    client.post(f"/api/media/{library.id('marker.jpg')}/rotate?degrees=90")
    out = Image.open(p).convert("RGB")
    assert out.size == (20, 40)
    r, g, b = out.getpixel((out.width - 3, 3))           # clockwise: top-left -> top-right
    assert r > 200 and g < 60


@pytest.mark.req("REQ-EDIT-003", "REQ-HTTP-002")
@pytest.mark.parametrize("q", ["?degrees=45", "?degrees=0", "?degrees=abc", "?degrees=1e3"])
def test_rotate_rejects_other_angles(client, photo, q):
    assert client.post(f"/api/media/{photo[0]}/rotate{q}").status_code == 400


@pytest.mark.req("REQ-EDIT-003")
def test_rotate_and_edit_refuse_videos_and_missing(client, library):
    library.video("V/v.mp4")
    library.photo("A/gone.jpg")
    library.scan()
    v, gone = library.id("v.mp4"), library.id("gone.jpg")
    assert client.post(f"/api/media/{v}/rotate?degrees=90").status_code == 400
    assert client.post(f"/api/media/{v}/edit", json={}).status_code == 400
    library.path("A/gone.jpg").unlink()
    assert client.post(f"/api/media/{gone}/rotate?degrees=90").status_code == 404
    assert client.post(f"/api/media/{gone}/edit", json={}).status_code == 404
    assert client.post("/api/media/0123456789abcdef/rotate?degrees=90").status_code == 404


# Pinned by mutation testing: the range ends and the reasons given.
@pytest.mark.req("REQ-EDIT-004")
@pytest.mark.parametrize("value, ok", [(0, True), (10, True), (-0.001, False), (10.001, False), (float("nan"), False)])
def test_edit_factors_are_accepted_from_0_to_10(client, photo, value, ok):
    mid, _ = photo
    r = client.post(f"/api/media/{mid}/edit", data=f'{{"brightness": {value}}}'.replace("nan", "NaN"),
                    content_type="application/json")
    assert r.status_code == (200 if ok else 400)
    if not ok:
        assert b"brightness must be between 0 and 10" in r.data


@pytest.mark.req("REQ-EDIT-004")
def test_a_factor_that_is_not_a_number_says_so(client, photo):
    r = client.post(f"/api/media/{photo[0]}/edit", json={"contrast": "high"})
    assert r.status_code == 400 and b"contrast must be a number" in r.data
