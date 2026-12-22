"""Pure helpers of app.py: classification, ids, filing, labels, geometry."""
import hashlib
import io
import time
from pathlib import Path

import pytest

import app as chitra


@pytest.mark.req("REQ-SCAN-002")
@pytest.mark.parametrize("ext, kind", [
    (".jpg", "photo"), (".JPG", "photo"), (".jpeg", "photo"), (".png", "photo"), (".gif", "photo"),
    (".webp", "photo"), (".heic", "photo"), (".HEIF", "photo"), (".bmp", "photo"),
    (".mp4", "video"), (".MOV", "video"), (".m4v", "video"), (".mkv", "video"), (".avi", "video"),
    (".webm", "video"), (".3gp", "video"),
    (".txt", None), (".dng", None), (".tif", None), ("", None), (".jpg.part", None),
])
def test_classify(ext, kind):
    assert chitra.classify(ext) == kind


@pytest.mark.req("REQ-SCAN-004")
def test_id_is_16_hex_of_sha1_of_the_absolute_path():
    p = Path("/photos/Trip/a.jpg")
    assert chitra.make_id(p) == hashlib.sha1(b"/photos/Trip/a.jpg").hexdigest()[:16]
    assert chitra.make_id(Path("/photos/Trip/é.jpg")) == hashlib.sha1("/photos/Trip/é.jpg".encode()).hexdigest()[:16]
    assert chitra.make_id(p) != chitra.make_id(Path("/photos/Trip/b.jpg"))


@pytest.mark.req("REQ-META-007")
@pytest.mark.parametrize("dms, ref, expected", [
    ((12, 58, 17.76), "N", 12 + 58 / 60 + 17.76 / 3600),
    ((12, 58, 17.76), "S", -(12 + 58 / 60 + 17.76 / 3600)),
    ((77, 35, 40.56), "E", 77 + 35 / 60 + 40.56 / 3600),
    ((77, 35, 40.56), "W", -(77 + 35 / 60 + 40.56 / 3600)),
    ((0, 0, 0), "N", 0.0),
])
def test_dms_to_decimal_degrees(dms, ref, expected):
    assert chitra._dms_to_dd(dms, ref) == pytest.approx(expected)


@pytest.mark.req("REQ-META-007")
@pytest.mark.parametrize("dms", [None, (), (1, 2), ("a", "b", "c"), 5])
def test_malformed_gps_gives_none(dms):
    assert chitra._dms_to_dd(dms, "N") is None


@pytest.mark.req("REQ-META-006")
@pytest.mark.parametrize("raw, clean", [
    (None, None), ("", None), ("   ", None), ("\x00\x00", None), ("Canon\x00", "Canon"),
    (b"NIKON CORPORATION\x00 ", "NIKON CORPORATION"), (b"\xff\xfeOk", "Ok"), ("  Pixel 8 ", "Pixel 8"), (42, "42"),
])
def test_clean_exif_strings(raw, clean):
    assert chitra._clean_exif_str(raw) == clean


@pytest.mark.req("REQ-META-010")
@pytest.mark.parametrize("t, label", [(0, ""), (-1, ""), (1 / 250, "1/250 s"), (1 / 3, "1/3 s"),
                                      (0.5, "1/2 s"), (1, "1 s"), (2.5, "2.5 s"), (30, "30 s")])
def test_shutter_labels(t, label):
    assert chitra._fmt_shutter(t) == label


@pytest.mark.req("REQ-THUMB-001")
@pytest.mark.parametrize("w, size", [
    (None, 480), ("", 480), ("abc", 480), ("1.5", 480), (0, 32), (-5, 32), (1, 32), (32, 32), (33, 160),
    (160, 160), (161, 480), (480, 480), (481, 1024), (1024, 1024), (5000, 1024), ("200", 480),
])
def test_thumb_sizes_snap_up(w, size):
    assert chitra.snap_thumb_size(w) == size


@pytest.mark.req("REQ-THUMB-001")
def test_rendition_paths(library):
    assert chitra.thumb_path_for("abc") == chitra.THUMB_DIR / "abc.jpg"       # legacy name kept
    assert chitra.thumb_path_for("abc", 32) == chitra.THUMB_DIR / "abc_32.jpg"
    assert chitra.preview_path_for("abc") == chitra.PREVIEW_DIR / "abc.jpg"


@pytest.mark.req("REQ-THUMB-004")
def test_placeholder_is_a_cached_grey_jpeg(tmp_path):
    from PIL import Image
    ph = chitra._placeholder_thumb()
    assert ph is chitra._placeholder_thumb()          # built once
    with Image.open(io.BytesIO(ph)) as im:
        assert im.format == "JPEG" and im.size == (480, 480)
    (tmp_path / "p.jpg").write_bytes(ph)
    (tmp_path / "q.jpg").write_bytes(ph[:-1] + b"\x00")
    assert chitra._is_placeholder_file(tmp_path / "p.jpg")
    assert not chitra._is_placeholder_file(tmp_path / "q.jpg")
    assert not chitra._is_placeholder_file(tmp_path / "missing.jpg")


@pytest.mark.req("REQ-THUMB-007")
def test_invalidate_removes_every_size_and_the_preview_only_for_that_id(library):
    for name in ("m1.jpg", "m1_32.jpg", "m1_1024.jpg", "m10.jpg", "m2.jpg"):
        (chitra.THUMB_DIR / name).write_bytes(b"x")
    (chitra.PREVIEW_DIR / "m1.jpg").write_bytes(b"x")
    chitra.invalidate_thumbs("m1")
    assert sorted(p.name for p in chitra.THUMB_DIR.iterdir()) == ["m10.jpg", "m2.jpg"]
    assert not (chitra.PREVIEW_DIR / "m1.jpg").exists()
    chitra.invalidate_thumbs("m1")                    # nothing left: no error


@pytest.mark.req("REQ-UPLOAD-005", "REQ-ORG-002")
@pytest.mark.parametrize("raw, clean", [
    (None, ""), ("", ""), ("  Trip  2024 ", "Trip 2024"), ("a/b\\c:d*e?f\"g<h>i|j", "abcdefghij"),
    ("..hidden", "hidden"), ("name.", "name"), ("tab\there", "tabhere"), ("x\x07y", "xy"), ("Ünïcødé 🎉", "Ünïcødé 🎉"),
])
def test_clean_dirname(raw, clean):
    assert chitra._clean_dirname(raw) == clean


@pytest.mark.req("REQ-UPLOAD-005")
@pytest.mark.parametrize("make, model, label", [
    ("samsung", "Galaxy Z Fold6", "samsung Galaxy Z Fold6"),
    ("Apple", "iPhone 13 mini", "Apple iPhone 13 mini"),
    ("Canon", "Canon EOS 5D Mark IV", "Canon EOS 5D Mark IV"),
    ("canon", "Canon EOS R5", "Canon EOS R5"),
    (None, "Pixel 8", "Pixel 8"), ("Google", None, "Google"), ("", "", None), (None, None, None),
    ("A/B", "C:D", "AB CD"), ("  ", "  ", None),
])
def test_camera_dir_name(make, model, label):
    assert chitra.camera_dir_name(make, model) == label


@pytest.mark.req("REQ-UPLOAD-005")
def test_organized_dir_uses_capture_month():
    when = time.mktime((2024, 6, 15, 12, 0, 0, 0, 0, -1))
    assert chitra.organized_dir("Google", "Pixel 8", when) == "Google Pixel 8/2024/06-Jun"
    assert chitra.organized_dir(None, None, when) is None
    now = time.localtime()
    assert chitra.organized_dir("X", "Y", None) == f"X Y/{now.tm_year}/{time.strftime('%m-%b', now)}"


@pytest.mark.req("REQ-UPLOAD-005")
def test_free_dest_suffixes_on_clash(tmp_path):
    assert chitra._free_dest(tmp_path, "a.jpg") == tmp_path / "a.jpg"
    (tmp_path / "a.jpg").write_bytes(b"1")
    assert chitra._free_dest(tmp_path, "a.jpg") == tmp_path / "a_1.jpg"
    (tmp_path / "a_1.jpg").write_bytes(b"1")
    assert chitra._free_dest(tmp_path, "a.jpg") == tmp_path / "a_2.jpg"
    (tmp_path / "noext").write_bytes(b"1")
    assert chitra._free_dest(tmp_path, "noext") == tmp_path / "noext_1"


@pytest.mark.req("REQ-CAM-001")
@pytest.mark.parametrize("make, model, label", [
    ("Apple", "iPhone 14 Pro", "iPhone 14 Pro"), ("Apple", None, "iPhone"), (None, "iPad Air", "iPad Air"),
    ("samsung", "SM-S918B", "Samsung Galaxy (SM-S918B)"), ("SAMSUNG", None, "Samsung Galaxy"),
    ("Google", "Pixel 8", "Pixel 8"), ("Google", None, "Google Pixel"), (None, "Pixel 7a", "Pixel 7a"),
    ("Canon", "Canon EOS 5D", "Canon EOS 5D"), ("NIKON", "Z 6", "NIKON Z 6"),
    (None, "Mystery", "Mystery"), ("DJI", None, "DJI"), (None, None, "Unknown device"),
])
def test_camera_labels(make, model, label):
    assert chitra._camera_label(make, model) == label


@pytest.mark.req("REQ-PASS-001")
@pytest.mark.parametrize("bbox, w, h", [
    ((400, 300, 600, 560), 1000, 1200), ((10, 10, 110, 140), 2000, 2000), ((0, 0, 50, 60), 80, 90),
    ((900, 900, 990, 1000), 1000, 1000), ((100, 5, 300, 400), 400, 420),
])
def test_passport_box_is_a_square_inside_the_image(bbox, w, h):
    x1, y1, x2, y2 = chitra.passport_crop_box(bbox, w, h)
    assert all(isinstance(v, int) for v in (x1, y1, x2, y2))
    assert abs((x2 - x1) - (y2 - y1)) <= 1
    assert 0 <= x1 < x2 <= w and 0 <= y1 < y2 <= h


@pytest.mark.req("REQ-PASS-001")
def test_passport_box_head_fraction_when_there_is_room():
    x1, y1, x2, y2 = chitra.passport_crop_box((900, 800, 1100, 1060), 4000, 4000)
    side = x2 - x1
    assert 0.5 <= 260 / side <= 0.69                  # head height / crop height
    assert x1 + side / 2 == pytest.approx(1000, abs=1)  # face centred
    assert y1 < 800                                   # room above the head


@pytest.mark.req("REQ-LOCK-002")
def test_visibility_sql_fragments():
    assert chitra.visible_clause() == "m.private_to IS NULL"
    assert chitra.visible_clause("x") == "x.private_to IS NULL"
    assert chitra._album_member_clause(None) == "m.private_to IS NULL"
    assert chitra._album_member_clause(7) == "(m.private_to IS NULL OR m.private_to = 7)"
    assert chitra._album_member_clause("7") == "(m.private_to IS NULL OR m.private_to = 7)"
    with pytest.raises((TypeError, ValueError)):
        chitra._album_member_clause("7 OR 1=1")         # never interpolates text


@pytest.mark.req("REQ-UPLOAD-004")
def test_stream_size_does_not_consume_the_stream():
    f = io.BytesIO(b"x" * 100)
    f.seek(10)
    assert chitra._stream_size(f) == 100
    assert f.tell() == 10

    class NoSeek:
        def tell(self):
            raise OSError("pipe")
    assert chitra._stream_size(NoSeek()) is None


# ---- pinned by mutation testing ----

@pytest.mark.req("REQ-META-007")
def test_dms_conversion_is_exact():
    assert chitra._dms_to_dd((12, 58, 17.76), "N") == 12 + 58 / 60.0 + 17.76 / 3600.0
    assert chitra._dms_to_dd((77, 35, 40.56), "W") == -(77 + 35 / 60.0 + 40.56 / 3600.0)


@pytest.mark.req("REQ-PASS-001")
def test_passport_headroom_is_55_percent_of_the_head():
    x1, y1, x2, y2 = chitra.passport_crop_box((900, 800, 1100, 1060), 4000, 4000)
    assert y1 == int(800 - 0.55 * 260)
    assert abs((x2 - x1) - 260 / 0.58) <= 1           # edges are truncated separately


@pytest.mark.req("REQ-AUTH-009")
def test_logged_urls_keep_everything_but_credentials():
    with chitra.app.test_request_context("/api/media?page=2&token=abc&a=1&a=2&Password=x&session=s"):
        assert chitra._loggable_path() == "/api/media?page=2&token=%2A%2A%2A&a=1&a=2&Password=%2A%2A%2A&session=%2A%2A%2A"
    with chitra.app.test_request_context("/api/media"):
        assert chitra._loggable_path() == "/api/media"
