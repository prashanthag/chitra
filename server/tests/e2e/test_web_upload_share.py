"""Uploading from the browser, and the share panel."""
import pytest

import support

pytestmark = pytest.mark.e2e


def payload(name, data, mime):
    return {"name": name, "mimeType": mime, "buffer": data}


@pytest.mark.req("REQ-WEB-008", "REQ-UPLOAD-004")
def test_upload_reports_new_and_duplicate_then_shows_recent_uploads(web, tmp_path):
    a = support.jpeg_bytes(color=(250, 10, 10))
    b = support.jpeg_bytes(color=(10, 250, 10))
    web.set_input_files("#fileInput", [payload("red.jpg", a, "image/jpeg"), payload("green.jpg", b, "image/jpeg"),
                                       payload("red-again.jpg", a, "image/jpeg")])
    web.wait_for_selector("#toast.on:has-text('Uploaded 2/3 (1 already in library)')")
    web.wait_for_selector('#nav .item.active[data-view="uploads"]')
    web.wait_for_function("document.querySelectorAll('#grid .tile').length == 3")


@pytest.mark.req("REQ-WEB-008")
def test_heic_is_accepted_even_when_the_browser_gives_it_no_type(web, tmp_path):
    h = support.heic(tmp_path / "IMG_1234.HEIC")
    web.set_input_files("#fileInput", [payload("IMG_1234.HEIC", h.read_bytes(), "")])
    web.wait_for_selector("#toast.on:has-text('Uploaded 1/1')", timeout=10_000)


@pytest.mark.req("REQ-WEB-008")
def test_non_media_files_are_refused_in_the_browser(web):
    web.set_input_files("#fileInput", [payload("notes.txt", b"hi", "text/plain")])
    web.wait_for_selector("#toast.on:has-text('No image/video files')")


def lan_ip():
    """This machine's address on the LAN (how phones and laptops reach it)."""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()
    return None if ip.startswith("127.") else ip


@pytest.mark.req("REQ-WEB-004", "REQ-SHARE-001", "REQ-SHARE-002")
def test_share_panel_on_plain_http_gives_a_working_link(live, page, context):
    """Over the LAN the page is not a secure context (localhost would be), so
    clipboard APIs are missing: the panel must say so and still hand over a link."""
    ip = lan_ip()
    if not ip:
        pytest.skip("no LAN address on this machine")
    srv = live(env={"HOST": ip})
    web = page
    web.goto(srv.url)
    web.wait_for_selector("#grid .tile")
    assert web.evaluate("window.isSecureContext") is False
    prompts = []
    web.on("dialog", lambda d: (prompts.append(d.default_value or d.message), d.accept()))
    web.locator("#grid .tile").first.click()
    web.click("#vShare")
    web.wait_for_selector("#sharepop.on")
    assert "Plain HTTP" in web.locator("#shareHint").inner_text()
    web.click("#shareLinkBtn")
    web.wait_for_timeout(500)
    url = next(p for p in prompts if "/s/" in p)
    viewer = context.new_page()
    viewer.goto(url)
    assert viewer.locator("img").count() == 1
    r = viewer.request.get(url + "/file")
    assert r.status == 200 and r.headers["content-type"] == "image/jpeg"
