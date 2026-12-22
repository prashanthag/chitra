"""Metadata read at index time and served by GET /api/media/<id>."""
import calendar

import pytest

import app as chitra
import support


@pytest.mark.req("REQ-META-006", "REQ-META-007")
def test_photo_camera_and_gps(library, client):
    library.photo("A/p.jpg", make="Google\x00", model=" Pixel 8 ", gps=(-33.8568, 151.2153))
    library.scan()
    r = library.row(library.id("p.jpg"))
    assert (r["camera_make"], r["camera_model"]) == ("Google", "Pixel 8")
    assert r["lat"] == pytest.approx(-33.8568, abs=1e-4) and r["lng"] == pytest.approx(151.2153, abs=1e-4)


@pytest.mark.req("REQ-META-007")
def test_western_and_southern_hemispheres(library):
    library.photo("A/w.jpg", gps=(40.7128, -74.0060))
    library.scan()
    r = library.row(library.id("w.jpg"))
    assert r["lat"] > 0 and r["lng"] < 0


@pytest.mark.req("REQ-META-008")
def test_video_facts_date_location_camera(library):
    library.video("V/clip.mp4", size="320x240", creation_time="2021-07-04T12:00:00Z",
                  location="+37.7749-122.4194/", make="Apple", model="iPhone 13")
    library.scan()
    r = library.row(library.id("clip.mp4"))
    assert r["kind"] == "video" and r["codec"] == "h264"
    assert (r["width"], r["height"]) == (320, 240)
    assert r["taken_at"] == calendar.timegm((2021, 7, 4, 12, 0, 0, 0, 0, 0))
    assert r["lat"] == pytest.approx(37.7749) and r["lng"] == pytest.approx(-122.4194)
    assert (r["camera_make"], r["camera_model"]) == ("Apple", "iPhone 13")
    assert r["bitrate"] and r["bitrate"] > 0


@pytest.mark.req("REQ-META-008")
def test_rotated_phone_clip_reports_displayed_orientation(library):
    library.video("V/portrait.mp4", size="320x240", rotate=90)
    library.scan()
    r = library.row(library.id("portrait.mp4"))
    assert (r["width"], r["height"]) == (240, 320)


@pytest.mark.req("REQ-META-008")
@pytest.mark.parametrize("local, utc", [("2024-06-15T10:00:00+0530", (2024, 6, 15, 4, 30)),
                                        ("2024-06-15T22:15:00-07:00", (2024, 6, 16, 5, 15)),
                                        ("2024-06-15T10:00:00+10:00", (2024, 6, 15, 0, 0))])
def test_iphone_clip_keys_date_place_and_camera(library, local, utc):
    """An iPhone .mov: QuickTime's own keys, the capture time in local time
    with its UTC offset (10:00 at +05:30 is 04:30 UTC)."""
    quicktime = ("-metadata", "com.apple.quicktime.make=Apple",
                 "-metadata", "com.apple.quicktime.model=iPhone 15 Pro",
                 "-metadata", f"com.apple.quicktime.creationdate={local}",
                 "-metadata", "com.apple.quicktime.location.ISO6709=+12.9716+077.5946+920.000/",
                 "-movflags", "use_metadata_tags")
    library.video("V/IMG_0001.mov", extra=quicktime)
    library.scan()
    r = library.row(library.id("IMG_0001.mov"))
    assert (r["camera_make"], r["camera_model"]) == ("Apple", "iPhone 15 Pro")
    assert r["taken_at"] == calendar.timegm(utc + (0, 0, 0, 0))
    assert r["lat"] == pytest.approx(12.9716) and r["lng"] == pytest.approx(77.5946)


@pytest.mark.req("REQ-META-008")
def test_upside_down_clip_keeps_its_width_and_height(library):
    library.video("V/flipped.mp4", size="320x240", rotate=180)
    library.scan()
    r = library.row(library.id("flipped.mp4"))
    assert (r["width"], r["height"]) == (320, 240)


@pytest.mark.req("REQ-META-008")
@pytest.mark.parametrize("stamp, year", [("1980-01-02T00:00:00Z", 1980), ("2035-12-31T00:00:00Z", 2035)])
def test_container_dates_at_the_edges_of_the_plausible_range_are_kept(library, stamp, year):
    library.video("V/edge.mp4", creation_time=stamp)
    library.scan()
    got = library.row(library.id("edge.mp4"))["taken_at"]
    assert got == calendar.timegm(tuple(int(x) for x in stamp[:10].split("-")) + (0, 0, 0, 0, 0, 0))


@pytest.mark.req("REQ-META-008")
# mp4 keeps dates as 32-bit seconds since 1904 (up to 2040), so these are the
# out-of-range probes a real file can carry.
@pytest.mark.parametrize("stamp", ["1970-01-01T00:00:00Z", "1979-12-31T00:00:00Z", "2036-01-01T00:00:00Z",
                                   "2038-01-01T00:00:00Z"])
def test_implausible_container_dates_are_ignored(library, stamp):
    p = library.video("V/odd.mp4", creation_time=stamp)
    library.scan()
    r = library.row(library.id("odd.mp4"))
    assert r["taken_at"] == pytest.approx(p.stat().st_mtime)     # fell back to the file date


@pytest.mark.req("REQ-META-009")
def test_detail_has_the_row_without_the_embedding_plus_place(library, client, monkeypatch):
    library.photo("A/p.jpg", gps=(12.9716, 77.5946))
    library.scan()
    mid = library.id("p.jpg")
    library.execute("ALTER TABLE media ADD COLUMN clip_embedding BLOB")
    library.set(mid, clip_embedding=b"\x00" * 2048)
    monkeypatch.setattr(chitra, "_place_for", lambda lat, lng: "Bengaluru, Karnataka, IN")
    d = client.get(f"/api/media/{mid}").get_json()
    assert "clip_embedding" not in d
    assert d["place"] == "Bengaluru, Karnataka, IN"
    assert d["path"].endswith("A/p.jpg") and d["name"] == "p.jpg"


@pytest.mark.req("REQ-META-009")
def test_place_lookup_is_cached_per_100m(monkeypatch, library):
    calls = []
    import types, sys
    fake = types.SimpleNamespace(search=lambda coords, mode=1: calls.append(coords) or
                                 [{"name": "Mysuru", "admin1": "Karnataka", "cc": "IN"}])
    monkeypatch.setitem(sys.modules, "reverse_geocoder", fake)
    assert chitra._place_for(12.2958, 76.6394) == "Mysuru, Karnataka, IN"
    assert chitra._place_for(12.29581, 76.63941) == "Mysuru, Karnataka, IN"   # same 3-decimal cell
    assert len(calls) == 1
    monkeypatch.setitem(sys.modules, "reverse_geocoder", None)
    assert chitra._place_for(1.0, 2.0) is None                # geocoder missing: no place, no error


@pytest.mark.req("REQ-META-010")
def test_exposure_strings(library, client):
    library.photo("A/e.jpg", make="Nikon", exposure={33437: 1.8, 33434: 1 / 125, 34855: 200, 37386: 26.0,
                                                     41989: 39, 42036: "Nikkor 26mm", 37380: 0.3, 37385: 1})
    library.scan()
    ex = client.get(f"/api/media/{library.id('e.jpg')}").get_json()["exposure"]
    assert ex == {"iso": "ISO 200", "aperture": "f/1.8", "shutter": "1/125 s",
                  "focal_length": "26 mm (39 mm equiv.)", "lens": "Nikkor 26mm",
                  "exposure_bias": "+0.3 EV", "flash": "Fired"}


@pytest.mark.req("REQ-META-010")
def test_exposure_missing_tags_are_absent_and_equal_focal_not_repeated(library, client):
    library.photo("A/f.jpg", exposure={37386: 26.0, 41989: 26})
    library.photo("A/none.jpg")
    library.scan()
    assert client.get(f"/api/media/{library.id('f.jpg')}").get_json()["exposure"] == {"focal_length": "26 mm"}
    assert client.get(f"/api/media/{library.id('none.jpg')}").get_json()["exposure"] == {}


@pytest.mark.req("REQ-META-011")
def test_video_info_strings(library, client):
    library.video("V/v.mp4", size="320x240", seconds=2, fps=25)
    library.scan()
    v = client.get(f"/api/media/{library.id('v.mp4')}").get_json()["video"]
    assert v["duration"] == "0:02"
    assert v["codec"] == "H264 · 320 × 240"
    assert v["frame_rate"] == "25 fps"
    assert v["bitrate"].endswith(" Mbit/s")


@pytest.mark.req("REQ-META-011")
def test_video_info_of_a_long_clip_formats_hours(monkeypatch, library):
    import json
    import subprocess
    out = {"format": {"duration": "3723.4", "bit_rate": "12345678"},
           "streams": [{"codec_type": "video", "codec_name": "hevc", "width": 3840, "height": 2160,
                        "avg_frame_rate": "30000/1001"}]}
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: type("R", (), {"stdout": json.dumps(out)})())
    assert chitra._video_info(library.path("x.mp4")) == {
        "duration": "1:02:03", "bitrate": "12.3 Mbit/s", "codec": "HEVC · 3840 × 2160", "frame_rate": "29.97 fps"}


@pytest.mark.req("REQ-META-009")
def test_detail_of_missing_file_and_unknown_id(library, client):
    library.photo("A/p.jpg")
    library.scan()
    mid = library.id("p.jpg")
    library.path("A/p.jpg").unlink()
    d = client.get(f"/api/media/{mid}").get_json()
    assert d["name"] == "p.jpg" and "exposure" not in d
    assert client.get("/api/media/0000000000000000").status_code == 404


# Pinned by mutation testing.
@pytest.mark.req("REQ-META-010")
def test_exposure_reads_multi_value_iso_and_a_one_mm_equivalent_difference(library, client):
    library.photo("A/m.jpg", exposure={34855: (100, 200), 37386: 26.0, 41989: 27})
    library.scan()
    ex = client.get(f"/api/media/{library.id('m.jpg')}").get_json()["exposure"]
    assert ex == {"iso": "ISO 100", "focal_length": "26 mm (27 mm equiv.)"}
