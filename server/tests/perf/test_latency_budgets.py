"""Latency budgets on a 20k-item library (REQ-PERF-001..003).

The library lives on the real disk (/var/tmp), not in RAM like the other
tests: these numbers are meant to resemble the server a family uses.
App time comes from the Server-Timing header, so the network is out of it.
"""
import random
import re
import sqlite3
import statistics
import time
from pathlib import Path

import pytest

import app as chitra
import support
from live import LiveServer

pytestmark = pytest.mark.perf
N = 20_000


def app_ms(resp) -> float:
    return float(re.search(r"app;dur=([\d.]+)", resp.headers["Server-Timing"]).group(1))


@pytest.fixture(scope="module")
def big():
    import tempfile
    root = Path(tempfile.mkdtemp(prefix="chitra-perf-", dir="/var/tmp"))
    srv = LiveServer(root / "srv", env={"LOG_REQUESTS": "0"})
    for i in range(120):                                     # real files for the thumbnail budget
        support.jpeg(srv.media / f"Real/{i:03d}.jpg", size=(640, 480), color=(i, 2 * i % 255, 90))
    srv.start()
    rng = random.Random(42)
    cams = [("Apple", f"iPhone {n}") for n in range(8, 16)] + [("samsung", "Galaxy S23"), ("Canon", "Canon EOS R6")]
    rows = []
    base = time.mktime((2005, 1, 1, 0, 0, 0, 0, 0, -1))
    for i in range(N):
        make, model = rng.choice(cams)
        taken = base + rng.random() * 20 * 365 * 86400
        up = i % 20 == 0
        rows.append((f"{i:016x}", f"/nowhere/{i}.jpg", f"IMG_{i:05d}.jpg", "photo" if i % 9 else "video",
                     ".jpg", 1_000_000 + i, taken, taken, f"Album{i % 40}" if not up else "uploads",
                     make, model, None if i % 50 else time.time(), 1 if up else 0, taken if not up else time.time() - i,
                     "Camera" if up else None, "Pixel" if up else None))
    conn = sqlite3.connect(srv.cache / "index.db")
    conn.executemany("INSERT INTO media (id, path, name, kind, ext, size, mtime, taken_at, album, camera_make, "
                     "camera_model, trashed_at, uploaded, added_at, source_folder, source_device) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    conn.execute("ANALYZE")
    conn.close()
    with srv.http() as c:
        for mid in [r[0] for r in srv.db("SELECT id FROM media WHERE album = 'Real'")]:
            c.get(f"/api/media/{mid}/thumb?v=0")             # warm the thumbnail cache
    yield srv
    srv.stop()
    import shutil
    shutil.rmtree(root, ignore_errors=True)


def median_ms(srv, path, n=15, method="GET", json=None):
    with srv.http() as c:
        c.request(method, path, json=json)                  # warm-up
        return statistics.median(app_ms(c.request(method, path, json=json)) for _ in range(n))


BUDGETS = [("media page 1 (dated)", "/api/media?page=1&per_page=80&dated=1", 30),
           ("media page 50 (dated)", "/api/media?page=50&per_page=80&dated=1", 40),
           ("recently uploaded", "/api/media?album=uploads&sort=added&per_page=80", 30),
           ("health", "/api/health", 60), ("timeline", "/api/timeline", 80),
           ("albums", "/api/albums", 150), ("cameras", "/api/cameras", 300)]


@pytest.mark.req("REQ-PERF-001")
@pytest.mark.parametrize("label, path, budget", BUDGETS)
def test_endpoint_budget(big, label, path, budget):
    ms = median_ms(big, path)
    assert ms <= budget, f"{label}: {ms:.1f} ms > {budget} ms"


@pytest.mark.req("REQ-PERF-001")
def test_cached_thumbnail_p95(big):
    ids = [r[0] for r in big.db("SELECT id FROM media WHERE album = 'Real'")]
    with big.http() as c:
        times = sorted(app_ms(c.get(f"/api/media/{mid}/thumb?v=0")) for mid in ids)
    p95 = times[int(len(times) * 0.95)]
    assert p95 <= 60, p95


@pytest.mark.req("REQ-PERF-003")
def test_backup_preflight_of_500_files(big):
    files = [{"name": f"IMG_{i:05d}.jpg", "size": 1_000_000 + i} for i in range(0, 1000, 2)]
    ms = median_ms(big, "/api/upload/check", n=5, method="POST", json={"files": files})
    assert ms <= 1000, ms


@pytest.mark.req("REQ-PERF-002")
def test_feed_queries_use_an_index(big):
    conn = sqlite3.connect(big.cache / "index.db")
    plan = " ".join(r[3] for r in conn.execute(
        "EXPLAIN QUERY PLAN SELECT m.id FROM media m LEFT JOIN favorites f ON f.media_id = m.id "
        "WHERE m.private_to IS NULL AND m.trashed_at IS NULL AND m.archived = 0 AND m.album != 'uploads' "
        "AND m.taken_at IS NOT NULL ORDER BY m.taken_at DESC LIMIT 80 OFFSET 0"))
    conn.close()
    assert "USING INDEX" in plan and "TEMP B-TREE" not in plan, plan
