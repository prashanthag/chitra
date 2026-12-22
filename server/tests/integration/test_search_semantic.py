"""/api/search_semantic with a stand-in CLIP model (real CLIP: tests/integration/test_ml_real.py)."""
import threading
import time

import numpy as np
import pytest
import torch

import app as chitra

VECS = {"red": [1, 0, 0, 0], "green": [0, 1, 0, 0], "blue": [0, 0, 1, 0], "night": [0, 0, 0, 1]}


class Tok:
    def __call__(self, texts):
        return torch.tensor([VECS.get(t.replace("a photo of ", ""), [0.5, 0.5, 0.5, 0.5]) for t in texts],
                            dtype=torch.float32)


class Model:
    def encode_text(self, t):
        return t


@pytest.fixture
def clip(library, monkeypatch):
    """Four embedded photos, one per direction, installed as a loaded index."""
    names = ["red.jpg", "green.jpg", "blue.jpg", "night.jpg"]
    for n in names:
        library.photo(f"A/{n}")
    library.scan()
    ids = [library.id(n) for n in names]
    embs = np.eye(4, dtype=np.float32)
    embs[0] = [0.9, 0.3, 0.1, 0.0]
    monkeypatch.setattr(chitra, "_clip_state", {"model": Model(), "tok": Tok(), "embs": embs / np.linalg.norm(embs, axis=1, keepdims=True),
                                                "ids": ids, "device": "cpu"})
    return dict(zip(names, ids))


@pytest.mark.req("REQ-SEARCH-001")
def test_results_are_ranked_by_similarity(client, clip):
    d = client.get("/api/search_semantic?q=red&top_k=3").get_json()
    assert d["q"] == "red" and d["total"] == 3
    assert [i["name"] for i in d["items"]] == ["red.jpg", "green.jpg", "blue.jpg"]
    assert set(d["items"][0]) >= {"id", "name", "kind", "edit_version", "favorite"}


@pytest.mark.req("REQ-SEARCH-003")
def test_fewer_embedded_photos_than_top_k(client, clip):
    d = client.get("/api/search_semantic?q=night").get_json()           # top_k defaults to 80
    assert d["items"][0]["name"] == "night.jpg" and d["total"] == 4
    assert client.get("/api/search_semantic?q=night&top_k=4").status_code == 200
    assert client.get("/api/search_semantic?q=night&top_k=200").get_json()["total"] == 4


@pytest.mark.req("REQ-SEARCH-001")
@pytest.mark.parametrize("top_k, n", [(0, 1), (-7, 1), (1, 1), (2, 2)])
def test_top_k_is_clamped(client, clip, top_k, n):
    assert client.get(f"/api/search_semantic?q=red&top_k={top_k}").get_json()["total"] == n


@pytest.mark.req("REQ-SEARCH-002")
def test_blank_query_and_missing_index(client, library):
    assert client.get("/api/search_semantic?q=%20").status_code == 400
    assert client.get("/api/search_semantic").status_code == 400
    library.photo("A/a.jpg")
    library.scan()
    assert client.get("/api/search_semantic?q=dog").status_code == 503       # no clip_embedding column


@pytest.mark.req("REQ-SEARCH-002", "REQ-HTTP-002")
def test_non_numeric_top_k_is_a_client_error(client, clip):
    assert client.get("/api/search_semantic?q=red&top_k=lots").status_code == 400


@pytest.mark.req("REQ-SEARCH-004")
def test_locked_uploads_and_undated_never_show(client, clip, library):
    library.set(clip["green.jpg"], private_to=1)
    library.set(clip["blue.jpg"], album="uploads")
    library.set(clip["night.jpg"], taken_at=None)
    assert [i["name"] for i in client.get("/api/search_semantic?q=red&top_k=4").get_json()["items"]] == ["red.jpg"]


@pytest.mark.req("REQ-SEARCH-004")
def test_items_trashed_after_loading_do_not_show(client, clip):
    client.post(f"/api/media/{clip['red.jpg']}/trash")
    names = [i["name"] for i in client.get("/api/search_semantic?q=red&top_k=4").get_json()["items"]]
    assert "red.jpg" not in names


@pytest.mark.req("REQ-SEARCH-005")
def test_index_loads_once_under_concurrent_first_requests(library, monkeypatch):
    calls = []

    def slow_load():
        calls.append(1)
        time.sleep(0.2)
        chitra._clip_state["embs"] = np.zeros((1, 4), np.float32)
        return True
    monkeypatch.setattr(chitra, "_load_clip_index_locked", slow_load)
    threads = [threading.Thread(target=chitra._load_clip_index) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert calls == [1]


@pytest.mark.req("REQ-SEARCH-002")
def test_loader_without_embeddings_or_column(library):
    library.photo("A/a.jpg")
    library.scan()
    with chitra.app.app_context():
        assert chitra._load_clip_index() is False                  # no column yet
        library.execute("ALTER TABLE media ADD COLUMN clip_embedding BLOB")
        assert chitra._load_clip_index() is False                  # column, no embeddings


@pytest.mark.req("REQ-MEM-004")
def test_memory_title_is_the_closest_label(clip):
    labels = chitra.MEMORY_LABELS
    vec = {lbl: [0, 0, 0, 0] for lbl in labels}
    vec["sunset"] = [0.9, 0.3, 0.1, 0.0]
    Tok.__call__ = lambda self, texts: torch.tensor(
        [vec.get(t.replace("a photo of ", ""), [0, 0, 0, 0]) for t in texts], dtype=torch.float32) + 1e-6
    try:
        assert chitra._memory_title_for([clip["red.jpg"]]) == "Sunset"
        assert chitra._memory_title_for([]) is None
        assert chitra._memory_title_for(["not-in-index"]) is None
    finally:
        del Tok.__call__
        Tok.__call__ = lambda self, texts: torch.tensor(
            [VECS.get(t.replace("a photo of ", ""), [0.5, 0.5, 0.5, 0.5]) for t in texts], dtype=torch.float32)
