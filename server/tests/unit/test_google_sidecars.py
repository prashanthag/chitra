"""Finding the JSON that belongs to a photo in a Takeout export."""
import pytest

import google_photos as gp

LONG = "PXL_20230704_123456789_with_a_really_long_name_indeed.jpg"


@pytest.mark.req("REQ-GOOGLE-012")
@pytest.mark.parametrize("media, sidecar, title", [
    ("IMG.jpg", "IMG.jpg.json", "IMG.jpg"),
    ("IMG.jpg", "IMG.jpg.supplemental-metadata.json", "IMG.jpg"),
    ("IMG_20230704_123456789.jpg", "IMG_20230704_123456789.jpg.supplemental-met.json", "x"),
    ("IMG(1).jpg", "IMG.jpg(1).json", "IMG.jpg"),
    ("IMG(1).jpg", "IMG.jpg.supplemental-metadata(1).json", "IMG.jpg"),
    ("IMG(3).jpg", "IMG(3).jpg.json", "IMG(3).jpg"),
    ("IMG-edited.jpg", "IMG.jpg.json", "IMG.jpg"),
    ("IMG-bearbeitet.jpg", "IMG.jpg.supplemental-metadata.json", "IMG.jpg"),
    ("IMG-edited(1).jpg", "IMG.jpg(1).json", "IMG.jpg"),
    ("IMG.MP4", "IMG.HEIC.json", "IMG.HEIC"),
    ("IMG(2).MOV", "IMG.JPG.supplemental-metadata(2).json", "IMG.JPG"),
    (LONG, LONG[:46] + ".json", LONG),
])
def test_finds_the_right_json(media, sidecar, title):
    s = gp.Sidecars()
    want = {"title": title}
    s.add("OTHER.jpg.json", {"title": "OTHER.jpg"})
    s.add(sidecar, want)
    assert s.find(media) is want


@pytest.mark.req("REQ-GOOGLE-012")
def test_does_not_take_a_neighbours_json():
    s = gp.Sidecars()
    s.add("IMG.jpg.json", {"title": "IMG.jpg"})
    s.add("IMG_1.jpg.supplemental-metadata.json", {"title": "IMG_1.jpg"})
    for other in ("IMG(1).jpg", "IMG_12.jpg", "IM.jpg", "IMG_1.png", "IMG_1.jpg.png"):
        assert s.find(other) is None, other
    a, b = {"title": LONG}, {"title": LONG[:46] + "_other.jpg"}
    s = gp.Sidecars()
    s.add(LONG[:46] + ".json", b)
    assert s.find(LONG) is None                     # same first 46 characters, another photo
    s.add(LONG[:46] + ".json", a)
    assert s.find(LONG) is a


@pytest.mark.req("REQ-GOOGLE-012")
@pytest.mark.parametrize("title, album", [("Photos from 2023", False), ("Fotos von 2023", False), ("Trip 2023", True),
                                          ("Photos from Ooty", True)])
def test_year_folders_are_not_albums(title, album):
    assert (gp._YEAR_DIR.match(title) is None) is album


@pytest.mark.req("REQ-GOOGLE-012")
def test_odd_facts_are_tolerated():
    assert gp._facts({"photoTakenTime": "x", "geoData": {"latitude": "nan", "longitude": 4}})["taken"] is None
    assert "lat" not in gp._facts({"geoData": {"latitude": 0, "longitude": 0}})
    assert "lat" not in gp._facts({"geoData": {"latitude": 912, "longitude": 5}})
    f = gp._facts({"geoData": {"latitude": 0.0, "longitude": 0.0}, "geoDataExif": {"latitude": -1.5, "longitude": 2}})
    assert (f["lat"], f["lng"]) == (-1.5, 2.0)
