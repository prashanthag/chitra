"""Serving videos: Range requests, the live transcode, and /play's choice."""
import subprocess

import pytest

import app as chitra
import support


@pytest.fixture
def clip(library):
    p = library.video("V/clip.mp4", size="160x120", seconds=2)
    library.scan()
    return library.id("clip.mp4"), p.read_bytes()


@pytest.mark.req("REQ-VIDEO-001")
def test_whole_file_without_range(client, clip):
    mid, data = clip
    r = client.get(f"/api/media/{mid}/full")
    assert r.status_code == 200 and r.data == data and r.mimetype == "video/mp4"


@pytest.mark.req("REQ-VIDEO-001")
@pytest.mark.parametrize("header, start, end", [
    ("bytes=0-99", 0, 99), ("bytes=100-", 100, None), ("bytes=10-10", 10, 10), ("bytes=0-", 0, None),
])
def test_byte_ranges(client, clip, header, start, end):
    mid, data = clip
    end = len(data) - 1 if end is None else end
    r = client.get(f"/api/media/{mid}/full", headers={"Range": header})
    assert r.status_code == 206
    assert r.data == data[start:end + 1]
    assert r.headers["Content-Range"] == f"bytes {start}-{end}/{len(data)}"
    assert r.headers["Content-Length"] == str(end - start + 1)
    assert r.headers["Accept-Ranges"] == "bytes"


@pytest.mark.req("REQ-VIDEO-001")
def test_range_past_the_end_is_clamped(client, clip):
    mid, data = clip
    r = client.get(f"/api/media/{mid}/full", headers={"Range": f"bytes=5-{len(data) * 2}"})
    assert r.status_code == 206 and r.data == data[5:]


@pytest.mark.req("REQ-VIDEO-001")
def test_suffix_range_is_the_last_n_bytes(client, clip):
    mid, data = clip
    r = client.get(f"/api/media/{mid}/full", headers={"Range": "bytes=-100"})
    assert r.status_code == 206
    assert r.data == data[-100:]
    assert r.headers["Content-Range"] == f"bytes {len(data) - 100}-{len(data) - 1}/{len(data)}"


@pytest.mark.req("REQ-VIDEO-001")
def test_unsatisfiable_range_is_416_with_the_size(client, clip):
    mid, data = clip
    r = client.get(f"/api/media/{mid}/full", headers={"Range": f"bytes={len(data) + 10}-"})
    assert r.status_code == 416
    assert r.headers.get("Content-Range") == f"bytes */{len(data)}"


@pytest.mark.req("REQ-VIDEO-001")
def test_unparseable_range_serves_the_whole_file(client, clip):
    mid, data = clip
    r = client.get(f"/api/media/{mid}/full", headers={"Range": "lines=1-2"})
    assert r.status_code == 200 and r.data == data


@pytest.mark.req("REQ-VIDEO-002")
def test_stream_is_fragmented_h264_capped_at_1080(library, client, tmp_path):
    library.video("V/tall.mp4", size="480x1440", seconds=1, audio=True)
    library.scan()
    r = client.get(f"/api/media/{library.id('tall.mp4')}/stream.mp4")
    assert r.status_code == 200 and r.mimetype == "video/mp4"
    out = tmp_path / "out.mp4"
    out.write_bytes(r.data)
    info = support.ffprobe(out)
    kinds = sorted(s["codec_type"] for s in info["streams"])
    v = [s for s in info["streams"] if s["codec_type"] == "video"][0]
    assert kinds == ["audio", "video"]
    assert v["codec_name"] == "h264" and v["height"] == 1080


@pytest.mark.req("REQ-VIDEO-002")
def test_stream_falls_back_to_cpu_when_the_gpu_yields_nothing(library, client, monkeypatch, tmp_path):
    library.video("V/v.mp4", size="160x120")
    library.scan()
    monkeypatch.setattr(chitra, "VIDEO_BACKEND", "nvidia")
    real = chitra.gpu.transcode_args

    def args(backend, *a, **k):
        if backend == "nvidia":
            return ["-f", "lavfi", "-i", "nullsrc", "-t", "0"], ["-c:v", "no_such_encoder"]
        return real(backend, *a, **k)
    monkeypatch.setattr(chitra.gpu, "transcode_args", args)
    r = client.get(f"/api/media/{library.id('v.mp4')}/stream.mp4")
    out = tmp_path / "o.mp4"
    out.write_bytes(r.data)
    assert len(r.data) > 1000
    assert [s["codec_name"] for s in support.ffprobe(out)["streams"]] == ["h264"]


@pytest.mark.req("REQ-VIDEO-003")
@pytest.mark.parametrize("size, vcodec, codecs, ext, bitrate, expect", [
    ("320x240", "libx264", None, ".mp4", None, "direct"),
    ("320x240", "libx265", None, ".mp4", None, "transcode"),     # hevc not declared by the client
    ("320x240", "libx265", "hevc", ".mp4", None, "direct"),
    ("320x1440", "libx264", None, ".mp4", None, "transcode"),    # taller than 1080
    ("320x240", "libx264", None, ".mkv", None, "transcode"),     # container
    ("320x240", "libx264", None, ".mp4", 40_000_000, "transcode"),  # bitrate ceiling
    ("320x240", "libx264", None, ".mp4", 0, "transcode"),        # unknown bitrate
])
def test_play_chooses_direct_or_transcode(library, client, size, vcodec, codecs, ext, bitrate, expect):
    library.video(f"V/c{ext}", size=size, vcodec=vcodec)
    library.scan()
    mid = library.id(f"c{ext}")
    if bitrate is not None:
        library.set(mid, bitrate=bitrate)
    r = client.get(f"/api/media/{mid}/play", query_string={"codecs": codecs} if codecs else {})
    assert r.status_code == 302
    assert r.headers["X-Chitra-Play"] == expect and r.headers["Cache-Control"] == "no-store"
    assert r.headers["Location"].endswith("/full" if expect == "direct" else "/stream.mp4")


@pytest.mark.req("REQ-VIDEO-003")
def test_play_probes_and_stores_missing_facts(library, client):
    library.video("V/old.mp4", size="320x240")
    library.scan()
    mid = library.id("old.mp4")
    library.set(mid, codec=None, height=None, width=None, bitrate=None)
    assert client.get(f"/api/media/{mid}/play").headers["X-Chitra-Play"] == "direct"
    r = library.row(mid)
    assert (r["codec"], r["width"], r["height"]) == ("h264", 320, 240) and r["bitrate"] > 0


@pytest.mark.req("REQ-VIDEO-004")
def test_play_and_stream_refuse_photos_and_missing_files(library, client):
    library.photo("A/p.jpg")
    library.video("V/v.mp4")
    library.scan()
    for route in ("play", "stream.mp4"):
        assert client.get(f"/api/media/{library.id('p.jpg')}/{route}").status_code == 404
    library.path("V/v.mp4").unlink()
    for route in ("play", "stream.mp4", "full"):
        assert client.get(f"/api/media/{library.id('v.mp4')}/{route}").status_code == 404


@pytest.mark.req("REQ-VIDEO-005")
def test_full_as_jpeg_converts_heic_and_keeps_orientation(library, client):
    support.heic(library.path("H/h.heic"), size=(60, 40))
    library.photo("A/rot.jpg", size=(60, 40), orientation=6)
    library.scan()
    from PIL import Image
    import io
    r = client.get(f"/api/media/{library.id('h.heic')}/full?as=jpeg")
    assert r.mimetype == "image/jpeg" and Image.open(io.BytesIO(r.data)).size == (60, 40)
    r = client.get(f"/api/media/{library.id('rot.jpg')}/full?as=jpeg")
    assert Image.open(io.BytesIO(r.data)).size == (40, 60)
    r = client.get(f"/api/media/{library.id('h.heic')}/full")
    assert r.data == library.path("H/h.heic").read_bytes()     # as-is without ?as=jpeg


# Pinned by mutation testing.
@pytest.mark.req("REQ-VIDEO-001")
def test_an_empty_suffix_range_is_ignored(client, clip):
    mid, data = clip
    r = client.get(f"/api/media/{mid}/full", headers={"Range": "bytes=-"})
    assert r.status_code == 200 and r.data == data


@pytest.mark.req("REQ-VIDEO-001")
def test_partial_content_keeps_the_video_type(client, clip):
    mid, _ = clip
    r = client.get(f"/api/media/{mid}/full", headers={"Range": "bytes=0-9"})
    assert r.status_code == 206 and r.headers["Content-Type"] == "video/mp4"


@pytest.mark.req("REQ-VIDEO-001")
def test_a_cached_video_is_not_sent_again(client, clip):
    mid, _ = clip
    etag = client.get(f"/api/media/{mid}/full").headers["ETag"]
    assert client.get(f"/api/media/{mid}/full", headers={"If-None-Match": etag}).status_code == 304
