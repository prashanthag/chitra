"""Scanning a library into the index."""
import pytest

import support


@pytest.mark.req("REQ-SCAN-002", "REQ-SCAN-005")
def test_scan_indexes_supported_files_by_kind_and_album(library):
    library.photo("Trip/a.jpg")
    library.video("Trip/b.mp4")
    library.photo("root.jpg")
    support.corrupt(library.path("Trip/notes.txt"), b"hello")
    library.scan()
    rows = {r["name"]: r for r in library.rows("SELECT name, kind, album FROM media")}
    assert rows == {
        "a.jpg": {"name": "a.jpg", "kind": "photo", "album": "Trip"},
        "b.mp4": {"name": "b.mp4", "kind": "video", "album": "Trip"},
        "root.jpg": {"name": "root.jpg", "kind": "photo", "album": "_root"},
    }
