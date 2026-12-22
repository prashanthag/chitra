"""Property tests over the pure logic."""
import hashlib
import io
import re
import struct
import time

import pytest
from hypothesis import assume, given, settings, strategies as st

import app as chitra


@pytest.mark.req("REQ-THUMB-001")
@given(st.integers(min_value=-10 ** 6, max_value=10 ** 6))
def test_snap_is_the_smallest_allowed_size_that_fits(w):
    s = chitra.snap_thumb_size(w)
    assert s in chitra.THUMB_SIZES
    if w <= chitra.THUMB_SIZES[-1]:
        assert s >= w and all(t < w for t in chitra.THUMB_SIZES if t < s)
    else:
        assert s == chitra.THUMB_SIZES[-1]


def reference_hash(data: bytes) -> str:
    h = hashlib.sha256(struct.pack(">Q", len(data)))
    h.update(data[:262144])
    if len(data) > 262144:
        start = max(262144, len(data) - 65536)
        h.update(data[start:start + 65536])
    return h.hexdigest()


@pytest.mark.req("REQ-HASH-001")
@settings(max_examples=60, deadline=None)
@given(size=st.one_of(st.integers(0, 2000), st.integers(262144 - 50, 262144 + 50),
                      st.integers(327680 - 50, 327680 + 50), st.integers(0, 2 * 1024 * 1024)),
       seed=st.integers(0, 255), start=st.integers(0, 1000))
def test_quick_hash_matches_the_formula_and_restores_position(size, seed, start):
    data = bytes((i * 7 + seed) & 0xFF for i in range(size))
    f = io.BytesIO(data)
    pos = min(start, size)
    f.seek(pos)
    assert chitra.quick_hash(f, size) == reference_hash(data)
    assert f.tell() == pos


@pytest.mark.req("REQ-UPLOAD-005", "REQ-ORG-002", "REQ-SEC-001")
@given(st.text(max_size=60))
def test_clean_dirname_is_a_safe_single_folder_name(s):
    out = chitra._clean_dirname(s)
    assert not re.search(r'[/\\:*?"<>|]', out)
    assert out == out.strip(". ") and "  " not in out
    assert all(ch.isprintable() for ch in out)
    assert chitra._clean_dirname(out) == out                 # idempotent


@pytest.mark.req("REQ-UPLOAD-005")
@given(st.one_of(st.none(), st.text(max_size=20)), st.one_of(st.none(), st.text(max_size=20)))
def test_camera_dir_name_is_one_safe_folder_or_none(make, model):
    out = chitra.camera_dir_name(make, model)
    if out is None:
        assert not chitra._clean_dirname(make) and not chitra._clean_dirname(model)
    else:
        assert out and "/" not in out and "\\" not in out and not out.startswith(".")


@pytest.mark.req("REQ-CAM-001")
@given(st.one_of(st.none(), st.text(max_size=15)), st.one_of(st.none(), st.text(max_size=15)))
def test_camera_label_is_never_empty(make, model):
    assert chitra._camera_label(make, model)


@pytest.mark.req("REQ-META-002")
@given(st.datetimes(min_value=__import__("datetime").datetime(1971, 1, 2),
                    max_value=__import__("datetime").datetime(2037, 12, 30)))
def test_exif_dates_round_trip(dt):
    dt = dt.replace(microsecond=0)
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        assume(time.localtime(time.mktime(dt.timetuple())).tm_hour == dt.hour)   # skip DST gaps
        assert chitra.parse_exif_datetime(dt.strftime(fmt)) == time.mktime(dt.timetuple())


@pytest.mark.req("REQ-META-002")
@given(st.datetimes(min_value=__import__("datetime").datetime(1971, 1, 2),
                    max_value=__import__("datetime").datetime(2037, 12, 30)),
       st.integers(-12 * 60, 14 * 60).map(lambda m: m - m % 15))
def test_zoned_iso_dates_are_exact(dt, offset_min):
    import calendar
    dt = dt.replace(microsecond=0)
    sign = "+" if offset_min >= 0 else "-"
    zone = f"{sign}{abs(offset_min) // 60:02d}:{abs(offset_min) % 60:02d}"
    got = chitra.parse_exif_datetime(dt.strftime("%Y-%m-%dT%H:%M:%S") + zone)
    assert got == calendar.timegm(dt.timetuple()) - offset_min * 60


@pytest.mark.req("REQ-PASS-001")
@given(w=st.integers(50, 5000), h=st.integers(50, 5000), data=st.data())
def test_passport_box_always_fits(w, h, data):
    x1 = data.draw(st.integers(0, w - 2))
    y1 = data.draw(st.integers(0, h - 2))
    x2 = data.draw(st.integers(x1 + 1, w))
    y2 = data.draw(st.integers(y1 + 1, h))
    a, b, c, d = chitra.passport_crop_box((x1, y1, x2, y2), w, h)
    assert 0 <= a <= c <= w and 0 <= b <= d <= h and abs((c - a) - (d - b)) <= 1


@pytest.mark.req("REQ-VIDEO-001")
@settings(max_examples=200, deadline=None)
@given(size=st.integers(1, 5000), data=st.data())
def test_range_responses_follow_rfc_7233(tmp_path_factory, size, data):
    p = tmp_path_factory.mktemp("r") / "f.bin"
    body = bytes(i & 0xFF for i in range(size))
    p.write_bytes(body)
    kind = data.draw(st.sampled_from(["closed", "open", "suffix"]))
    if kind == "closed":
        a = data.draw(st.integers(0, size + 10))
        b = data.draw(st.integers(a, size + 20))
        header, want = f"bytes={a}-{b}", (a, min(b, size - 1))
    elif kind == "open":
        a = data.draw(st.integers(0, size + 10))
        header, want = f"bytes={a}-", (a, size - 1)
    else:
        n = data.draw(st.integers(1, size + 10))
        header, want = f"bytes=-{n}", (max(0, size - n), size - 1)
    with chitra.app.test_request_context(headers={"Range": header}):
        resp = chitra.serve_with_range(p, "video/mp4")
        resp.direct_passthrough = False
        a, b = want
        if a > b or a >= size:
            assert resp.status_code == 416
            assert resp.headers.get("Content-Range") == f"bytes */{size}"
        else:
            assert resp.status_code == 206, header
            assert resp.get_data() == body[a:b + 1], header
            assert resp.headers["Content-Range"] == f"bytes {a}-{b}/{size}"
