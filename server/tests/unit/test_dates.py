"""Capture-date parsing (parse_exif_datetime) and EXIF date extraction."""
import calendar
import time

import pytest

import app as chitra


@pytest.mark.req("REQ-META-002")
@pytest.mark.parametrize("value, expected", [
    ("2014:10:10 21:15:25", time.mktime((2014, 10, 10, 21, 15, 25, 0, 0, -1))),
    ("2014-10-10 21:15:25", time.mktime((2014, 10, 10, 21, 15, 25, 0, 0, -1))),
    ("2014:10:10 21:15", time.mktime((2014, 10, 10, 21, 15, 0, 0, 0, -1))),
    ("2014-10-10T21:15:25Z", calendar.timegm((2014, 10, 10, 21, 15, 25, 0, 0, 0))),
    ("2014-10-10T21:15:25-07:00", calendar.timegm((2014, 10, 11, 4, 15, 25, 0, 0, 0))),
    ("2014-10-10T21:15:25+0530", calendar.timegm((2014, 10, 10, 15, 45, 25, 0, 0, 0))),
    ("2014-10-10T21:15:25.123+05:30", calendar.timegm((2014, 10, 10, 15, 45, 25, 0, 0, 0))),
])
def test_accepted_date_forms(value, expected):
    assert chitra.parse_exif_datetime(value) == pytest.approx(expected)


@pytest.mark.req("REQ-META-003")
@pytest.mark.parametrize("value", [
    None, "", "   ", "0000:00:00 00:00:00", "0000-00-00T00:00:00Z", "\x00\x00", "garbage",
    "2014:13:10 21:15:25", "2014:02:31 10:00:00", "2014-02-30T10:00:00Z", "2014-10-10T25:00:00Z",
    "2014/10/10 21:15:25", "10:10:2014 21:15:25",
])
def test_unset_or_impossible_dates_give_nothing(value):
    assert chitra.parse_exif_datetime(value) is None


@pytest.mark.req("REQ-META-002")
def test_trailing_nul_and_whitespace_are_tolerated():
    assert chitra.parse_exif_datetime(" 2014:10:10 21:15:25\x00") == chitra.parse_exif_datetime("2014:10:10 21:15:25")


@pytest.mark.req("REQ-META-002")
def test_naive_iso_is_local_time_like_a_camera_clock():
    assert chitra.parse_exif_datetime("2014-10-10T21:15:25") == pytest.approx(
        time.mktime((2014, 10, 10, 21, 15, 25, 0, 0, -1)))


@pytest.mark.req("REQ-META-004")
@pytest.mark.parametrize("tag", ["exif:DateTimeOriginal", "photoshop:DateCreated", "xmp:CreateDate",
                                 "exif:DateTimeDigitized"])
@pytest.mark.parametrize("element", [False, True])
def test_xmp_dates_in_attribute_or_element_form(tmp_path, tag, element):
    import support
    p = support.jpeg(tmp_path / "x.jpg", xmp=support.xmp_packet("2011-05-06T07:08:09Z", tag, element))
    assert chitra._xmp_taken_at(p) == calendar.timegm((2011, 5, 6, 7, 8, 9, 0, 0, 0))


@pytest.mark.req("REQ-META-004")
def test_xmp_without_a_packet_or_date_gives_nothing(tmp_path):
    import support
    assert chitra._xmp_taken_at(support.jpeg(tmp_path / "plain.jpg")) is None
    assert chitra._xmp_taken_at(tmp_path / "missing.jpg") is None
    p = support.jpeg(tmp_path / "nodate.jpg", xmp=b"<x:xmpmeta><rdf:RDF></rdf:RDF></x:xmpmeta>")
    assert chitra._xmp_taken_at(p) is None
    p = support.jpeg(tmp_path / "unset.jpg", xmp=support.xmp_packet("0000:00:00 00:00:00"))
    assert chitra._xmp_taken_at(p) is None


@pytest.mark.req("REQ-META-001")
def test_exif_date_precedence(tmp_path):
    """DateTimeOriginal (sub-IFD) wins over Digitized, which wins over the
    top-level DateTime; XMP only when EXIF has none."""
    import support
    t = lambda s: chitra.parse_exif_datetime(s)  # noqa: E731
    p = support.jpeg(tmp_path / "a.jpg", taken="2001:01:01 01:01:01", digitized="2002:02:02 02:02:02",
                     top_datetime="2003:03:03 03:03:03", xmp=support.xmp_packet("2004-04-04T04:04:04Z"))
    assert chitra.extract_exif(p, "photo")["taken_at"] == t("2001:01:01 01:01:01")
    p = support.jpeg(tmp_path / "b.jpg", digitized="2002:02:02 02:02:02", top_datetime="2003:03:03 03:03:03")
    assert chitra.extract_exif(p, "photo")["taken_at"] == t("2002:02:02 02:02:02")
    p = support.jpeg(tmp_path / "c.jpg", top_datetime="2003:03:03 03:03:03")
    assert chitra.extract_exif(p, "photo")["taken_at"] == t("2003:03:03 03:03:03")
    p = support.jpeg(tmp_path / "d.jpg", taken="0000:00:00 00:00:00", xmp=support.xmp_packet("2004-04-04T04:04:04Z"))
    assert chitra.extract_exif(p, "photo")["taken_at"] == calendar.timegm((2004, 4, 4, 4, 4, 4, 0, 0, 0))


@pytest.mark.req("REQ-META-005")
def test_no_capture_date_falls_back_to_mtime_only_when_asked(tmp_path):
    import os
    import support
    p = support.jpeg(tmp_path / "nodate.jpg")
    os.utime(p, (1_500_000_000, 1_500_000_000))
    assert chitra.extract_exif(p, "photo")["taken_at"] == 1_500_000_000
    assert "taken_at" not in chitra.extract_exif(p, "photo", mtime_fallback=False)
    assert chitra.extract_taken_at(p, "photo") == 1_500_000_000


# Pinned by mutation testing: only the first 19 characters are the time.
@pytest.mark.req("REQ-META-002")
@pytest.mark.parametrize("value", ["2014:10:10 21:15:25.50", "2014:10:10 21:15:25+05:30", "2014:10:10 21:15:25 UTC"])
def test_exif_dates_with_text_after_the_seconds(value):
    assert chitra.parse_exif_datetime(value) == time.mktime((2014, 10, 10, 21, 15, 25, 0, 0, -1))
