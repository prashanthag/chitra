"""Names in any script, and inputs at and beyond the sizes the code expects."""
import io
import os

import pytest
from PIL import Image

import app as chitra
import support

NAMES = ["ಕನ್ನಡ ಫೋಟೋ.jpg", "मराठी.jpg", "été à Paris.jpg", "日本の写真.jpg", "emoji 🎉🌅.jpg", "مرحبا.jpg",
         "with 'quotes' & \"double\".jpg", "tab\tname.jpg", "a" * 240 + ".jpg", "semi;colon#hash%percent.jpg"]


@pytest.mark.req("REQ-SCAN-002", "REQ-THUMB-001", "REQ-META-009")
@pytest.mark.parametrize("name", NAMES)
def test_any_file_name_is_indexed_rendered_and_served(client, library, name):
    library.photo(f"Trip/{name}")
    library.scan()
    mid = library.id(name)
    assert client.get(f"/api/media/{mid}").get_json()["name"] == name
    assert client.get(f"/api/media/{mid}/thumb").mimetype == "image/jpeg"
    assert client.get(f"/api/media/{mid}/full").data == library.path(f"Trip/{name}").read_bytes()
    t = client.post(f"/api/media/{mid}/share").get_json()["token"]
    assert client.get(f"/s/{t}").status_code == 200


@pytest.mark.req("REQ-UPLOAD-001", "REQ-UPLOAD-005")
@pytest.mark.parametrize("name", NAMES[:6])
def test_any_file_name_uploads(client, library, name):
    r = client.post("/api/upload", data={"file": (io.BytesIO(support.jpeg_bytes()), name)},
                    content_type="multipart/form-data").get_json()
    assert r["items"][0]["indexed"] is True
    assert library.row(r["items"][0]["id"])["name"] == name


@pytest.mark.req("REQ-FEED-005")
@pytest.mark.parametrize("stored, query", [("été.jpg", "ÉTÉ"), ("Ärger.jpg", "ärger"), ("ಕನ್ನಡ.jpg", "ಕನ್ನ"),
                                           ("PARIS.jpg", "paris")])
def test_filename_search_is_case_insensitive_beyond_ascii(client, library, stored, query):
    library.photo(f"A/{stored}")
    library.scan()
    assert [i["name"] for i in client.get("/api/media", query_string={"q": query}).get_json()["items"]] == [stored]


@pytest.mark.req("REQ-UALB-001", "REQ-PEOPLE-005")
@pytest.mark.parametrize("name", ["Amma's 60th 🎂", "ದೀಪಾವಳಿ", "<b>&amp;</b>", "x" * 10000])
def test_album_and_person_names(client, library, name):
    a = client.post("/api/user_albums", json={"name": name}).get_json()["album"]
    assert a["name"] == name.strip()[:120]
    p = client.post("/api/persons", json={"name": name}).get_json()
    assert p["name"] == name.strip()


@pytest.mark.req("REQ-THUMB-004", "REQ-SCAN-012")
def test_decompression_bomb_gets_a_placeholder_not_a_crash(client, library):
    p = library.path("A/bomb.png")
    p.parent.mkdir(parents=True)
    Image.new("1", (16000, 16000)).save(p, optimize=True)          # 256 Mpx in a small file
    library.scan()
    mid = library.id("bomb.png")
    r = client.get(f"/api/media/{mid}/thumb")
    assert r.status_code == 200 and r.data == chitra._placeholder_thumb()
    assert client.get(f"/api/media/{mid}").status_code == 200


@pytest.mark.req("REQ-FEED-001")
def test_a_thousand_items_page_cleanly(client, library):
    rows = [(f"id{i:014d}", f"/x/{i}.jpg", f"{i}.jpg", "photo", ".jpg", 1.0 + i, 1000.0 + i, "A", 0.0)
            for i in range(1000)]
    with library.connect() as c:
        c.executemany("INSERT INTO media (id, path, name, kind, ext, mtime, taken_at, album, added_at) "
                      "VALUES (?,?,?,?,?,?,?,?,?)", rows)
    seen = []
    for page in range(1, 7):
        seen += [i["id"] for i in client.get(f"/api/media?page={page}&per_page=200").get_json()["items"]]
    assert len(seen) == len(set(seen)) == 1000
