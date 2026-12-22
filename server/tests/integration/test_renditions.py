"""Thumbnails, previews, placeholders, caching headers, invalidation."""
import io

import pytest
from PIL import Image

import app as chitra
import support


def img(resp):
    return Image.open(io.BytesIO(resp.data))


@pytest.mark.req("REQ-THUMB-001")
@pytest.mark.parametrize("w, edge", [(None, 480), (32, 32), (100, 160), (480, 480), (900, 1024), (4000, 1024)])
def test_thumb_sizes(library, client, w, edge):
    library.photo("A/big.jpg", size=(2400, 1600))
    library.scan()
    q = {"w": w} if w else {}
    r = client.get(f"/api/media/{library.id('big.jpg')}/thumb", query_string=q)
    assert r.status_code == 200 and r.mimetype == "image/jpeg"
    assert max(img(r).size) == edge


@pytest.mark.req("REQ-THUMB-001")
def test_small_photos_are_never_upscaled(library, client):
    library.photo("A/small.jpg", size=(100, 50))
    library.scan()
    assert img(client.get(f"/api/media/{library.id('small.jpg')}/thumb?w=1024")).size == (100, 50)


@pytest.mark.req("REQ-THUMB-002")
def test_exif_orientation_is_applied(library, client):
    library.photo("A/portrait.jpg", size=(200, 100), orientation=6)
    library.scan()
    assert img(client.get(f"/api/media/{library.id('portrait.jpg')}/thumb")).size == (100, 200)
    assert img(client.get(f"/api/media/{library.id('portrait.jpg')}/preview")).size == (100, 200)


@pytest.mark.req("REQ-THUMB-002")
@pytest.mark.parametrize("make", [
    lambda p: support.png(p.with_suffix(".png"), mode="RGBA"),
    lambda p: support.png(p.with_suffix(".png"), mode="P"),
    lambda p: support.image(p.with_suffix(".gif"), "GIF"),
    lambda p: support.image(p.with_suffix(".webp"), "WEBP"),
    lambda p: support.image(p.with_suffix(".bmp"), "BMP"),
    lambda p: support.heic(p.with_suffix(".heic")),
])
def test_every_photo_format_renders_to_rgb_jpeg(library, client, make):
    path = make(library.path("F/x"))
    library.scan()
    r = client.get(f"/api/media/{library.id(path.name)}/thumb")
    im = img(r)
    assert im.format == "JPEG" and im.mode == "RGB"


@pytest.mark.req("REQ-THUMB-002")
def test_cmyk_jpeg_renders(library, client):
    p = library.path("F/cmyk.jpg")
    p.parent.mkdir(parents=True)
    Image.new("CMYK", (50, 40), (0, 100, 200, 0)).save(p, "JPEG")
    library.scan()
    assert img(client.get(f"/api/media/{library.id('cmyk.jpg')}/thumb")).mode in ("RGB", "L")


@pytest.mark.req("REQ-THUMB-003")
def test_video_thumb_skips_dark_opening_frames(library, client):
    # Two dark seconds, then picture: the 1 s frame is black, the 5 s one is not
    # (the thumbnailer tries 1, 5, 15 and 0 seconds).
    library.video("V/dark.mp4", size="320x240", seconds=6, dark_seconds=2)
    library.scan()
    im = img(client.get(f"/api/media/{library.id('dark.mp4')}/thumb")).convert("L")
    assert sum(im.getdata()) / (im.size[0] * im.size[1]) > 16


@pytest.mark.req("REQ-THUMB-003")
def test_video_thumb_skips_dim_opening_frames_too(library, client):
    # Pinned by mutation testing: a dim grey opening (mean 12 of 255) is as
    # useless as a black one, and the brightness is the mean, not the sum.
    library.video("V/dim.mp4", size="320x240", seconds=6, dark_seconds=2, dark_color="0x0c0c0c")
    library.scan()
    im = img(client.get(f"/api/media/{library.id('dim.mp4')}/thumb")).convert("L")
    assert sum(im.getdata()) / (im.size[0] * im.size[1]) > 16


@pytest.mark.req("REQ-THUMB-003")
def test_video_thumb_falls_back_to_cpu_when_gpu_decode_fails(library, client, monkeypatch):
    library.video("V/v.mp4", size="320x240")
    library.scan()
    monkeypatch.setattr(chitra, "VIDEO_BACKEND", "nvidia")
    real = chitra._ffmpeg_thumb_cmd
    tried = []

    def cmd(src, dst, seek, backend, size=480):
        tried.append(backend)
        c = real(src, dst, seek, backend, size)
        return c if backend == "cpu" else ["false"]          # the GPU attempt fails
    monkeypatch.setattr(chitra, "_ffmpeg_thumb_cmd", cmd)
    r = client.get(f"/api/media/{library.id('v.mp4')}/thumb")
    assert img(r).size[0] == 320
    assert tried[:2] == ["nvidia", "cpu"]


@pytest.mark.req("REQ-THUMB-004")
def test_unreadable_source_gets_a_short_lived_placeholder_and_one_attempt(library, client, monkeypatch):
    support.corrupt(library.path("A/bad.jpg"))
    library.scan()
    mid = library.id("bad.jpg")
    attempts = []
    real = chitra.make_photo_thumb
    monkeypatch.setattr(chitra, "make_photo_thumb", lambda *a, **k: attempts.append(1) or real(*a, **k))
    for _ in range(3):
        r = client.get(f"/api/media/{mid}/thumb?v=0")
        assert r.data == chitra._placeholder_thumb()
        assert "immutable" not in r.headers["Cache-Control"] and "max-age=600" in r.headers["Cache-Control"]
    assert attempts == [1]


@pytest.mark.req("REQ-THUMB-004")
def test_missing_source_file_gets_the_placeholder(library, client):
    library.photo("A/gone.jpg")
    library.scan()
    mid = library.id("gone.jpg")
    library.path("A/gone.jpg").unlink()
    assert client.get(f"/api/media/{mid}/thumb").data == chitra._placeholder_thumb()
    assert client.get(f"/api/media/{mid}/preview").data == chitra._placeholder_thumb()


@pytest.mark.req("REQ-THUMB-005")
def test_cache_headers_and_conditional_requests(library, client):
    library.photo("A/a.jpg")
    library.scan()
    mid = library.id("a.jpg")
    r = client.get(f"/api/media/{mid}/thumb?v=3")
    assert "max-age=31536000" in r.headers["Cache-Control"] and "immutable" in r.headers["Cache-Control"]
    r2 = client.get(f"/api/media/{mid}/thumb")
    assert "max-age=600" in r2.headers["Cache-Control"] and "immutable" not in r2.headers["Cache-Control"]
    etag = r.headers.get("ETag")
    assert etag
    assert client.get(f"/api/media/{mid}/thumb?v=3", headers={"If-None-Match": etag}).status_code == 304
    lm = r.headers["Last-Modified"]
    assert client.get(f"/api/media/{mid}/thumb?v=3", headers={"If-Modified-Since": lm}).status_code == 304


@pytest.mark.req("REQ-THUMB-006")
def test_preview_is_capped_at_2048_and_videos_use_their_frame(library, client):
    library.photo("A/huge.jpg", size=(4096, 3072))
    library.video("V/v.mp4", size="640x480")
    library.scan()
    assert max(img(client.get(f"/api/media/{library.id('huge.jpg')}/preview")).size) == 2048
    assert img(client.get(f"/api/media/{library.id('v.mp4')}/preview")).size == (640, 480)


@pytest.mark.req("REQ-THUMB-007")
def test_edit_invalidates_every_size_and_the_preview(library, client):
    library.photo("A/a.jpg", size=(400, 300))
    library.scan()
    mid = library.id("a.jpg")
    for w in (32, 160, 480, 1024):
        client.get(f"/api/media/{mid}/thumb?w={w}")
    client.get(f"/api/media/{mid}/preview")
    assert len(list(chitra.THUMB_DIR.glob(f"{mid}*"))) == 4
    assert client.post(f"/api/media/{mid}/rotate?degrees=90").status_code == 200
    assert list(chitra.THUMB_DIR.glob(f"{mid}*")) == [] and not chitra.preview_path_for(mid).exists()
    assert img(client.get(f"/api/media/{mid}/thumb")).size == (300, 400)


@pytest.mark.req("REQ-THUMB-001")
def test_thumb_of_unknown_id_is_404(library, client):
    assert client.get("/api/media/0123456789abcdef/thumb").status_code == 404
    assert client.get("/api/media/0123456789abcdef/preview").status_code == 404
