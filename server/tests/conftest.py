"""Shared fixtures for the chitra server suite.

Safety first: server/.env points PHOTO_ROOT at the real photo library and
app.py would otherwise put its index in server/cache. Both are forced to a
throwaway directory *before* app.py is imported (python-dotenv never
overrides a variable that is already set), and every test gets its own
fresh library on top of that.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
for _p in (str(SERVER), str(TESTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# Throwaway libraries live in RAM when possible: every SQLite commit on the
# real disk costs an fsync (~30 ms on this machine), which made the suite
# spend minutes waiting on I/O it does not test. CHITRA_TEST_TMP overrides;
# the performance tests use the real disk on purpose (see tests/perf).
_shm = Path(os.environ.get("CHITRA_TEST_TMP", "/dev/shm"))
if os.access(_shm, os.W_OK):
    _tmp = _shm / "chitra-tests"
    _tmp.mkdir(exist_ok=True)
    os.environ["TMPDIR"] = str(_tmp)
    tempfile.tempdir = None                  # re-read TMPDIR
_BOOT = Path(tempfile.mkdtemp(prefix="chitra-pytest-boot-"))
os.environ["PHOTO_ROOT"] = str(_BOOT / "media")
os.environ["CACHE_DIR"] = str(_BOOT / "cache")
os.environ["CHITRA_READONLY"] = "0"
os.environ["LOG_REQUESTS"] = "0"
os.environ.setdefault("GPU_BACKEND", "cpu")     # deterministic video paths; GPU tests opt in
os.environ.setdefault("CLIP_WARM", "0")
(_BOOT / "media").mkdir(parents=True, exist_ok=True)

import pytest  # noqa: E402

import app as chitra  # noqa: E402
import support  # noqa: E402

_TMP_ROOTS = {Path(tempfile.gettempdir()).resolve(), Path("/tmp").resolve(), Path("/var/tmp").resolve()}


def _assert_throwaway(path: Path) -> None:
    p = Path(path).resolve()
    if not any(root in p.parents for root in _TMP_ROOTS):
        raise RuntimeError(f"refusing to run tests against a non-temporary path: {p}")


_assert_throwaway(chitra.MEDIA_ROOT)
_assert_throwaway(chitra.DB_PATH)


# ---------- requirement tags ----------

def pytest_configure(config):
    config.addinivalue_line("markers", "req(*ids): requirement IDs this test covers (docs/testing/requirements.md)")


def pytest_addoption(parser):
    parser.addoption("--req-map", default=None,
                     help="write a JSON map {test node id: [requirement ids]} to this path")
    parser.addoption("--strict-req", action="store_true",
                     help="fail collection when a test carries no @pytest.mark.req")


def _req_ids(item) -> list[str]:
    ids: list[str] = []
    for m in item.iter_markers("req"):
        ids.extend(m.args)
    return sorted(set(ids))


def pytest_collection_modifyitems(session, config, items):
    untagged = [it.nodeid for it in items if not _req_ids(it)]
    if config.getoption("--strict-req") and untagged:
        raise pytest.UsageError("tests without a requirement tag:\n  " + "\n  ".join(untagged))
    out = config.getoption("--req-map")
    if out:
        Path(out).write_text(json.dumps({it.nodeid: _req_ids(it) for it in items}, indent=1))


# ---------- a fresh library per test ----------

class Library:
    """A throwaway media root + cache the app is pointed at for one test."""

    def __init__(self, root: Path):
        self.root = root
        self.media = root / "media"
        self.cache = root / "cache"

    @property
    def db_path(self) -> Path:
        return self.cache / "index.db"

    def path(self, rel: str) -> Path:
        return self.media / rel

    # files
    def photo(self, rel: str, **kw) -> Path:
        return support.jpeg(self.path(rel), **kw)

    def video(self, rel: str, **kw) -> Path:
        return support.video(self.path(rel), **kw)

    def scan(self) -> "Library":
        chitra.scan_once()
        return self

    # index
    def id(self, name: str) -> str:
        rows = self.rows("SELECT id FROM media WHERE name = ? OR path = ?", (name, str(self.path(name))))
        assert rows, f"{name} is not indexed"
        return rows[0]["id"]

    def row(self, mid: str) -> dict:
        rows = self.rows("SELECT * FROM media WHERE id = ?", (mid,))
        assert rows, f"no media row {mid}"
        return rows[0]

    def rows(self, sql: str, args=()) -> list[dict]:
        return support.db_rows(self.db_path, sql, args)

    def execute(self, sql: str, args=()) -> int:
        return support.db_exec(self.db_path, sql, args)

    def set(self, mid: str, **cols) -> None:
        sets = ", ".join(f"{k} = ?" for k in cols)
        self.execute(f"UPDATE media SET {sets} WHERE id = ?", (*cols.values(), mid))

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn


@pytest.fixture
def library(tmp_path, monkeypatch) -> Library:
    """An empty library and index; the app's globals point at it for the
    duration of the test (monkeypatch restores them afterwards)."""
    lib = Library(tmp_path)
    support.point_app_at(chitra, lib.media, lib.cache, setattr_=monkeypatch.setattr)
    monkeypatch.setattr(chitra, "READ_ONLY", False)
    monkeypatch.setattr(chitra, "_scan_state",
                        {"running": False, "scanned": 0, "total_seen": 0, "started_at": 0.0})
    monkeypatch.setattr(chitra, "_organize_state",
                        {"running": False, "moved": 0, "skipped": 0, "total": 0})
    monkeypatch.setattr(chitra, "_clip_state", {"model": None, "tok": None, "embs": None, "ids": None})
    monkeypatch.setattr(chitra, "_place_cache", {})
    chitra.init_db()
    return lib


@pytest.fixture
def client(library):
    return chitra.app.test_client()


def new_client():
    return chitra.app.test_client()


# ---------- accounts ----------

PASSWORDS = {"ana": "ana-pass", "ben": "ben-pass", "kit": "kit-pass"}


# scrypt makes every account and login cost ~50 ms on purpose; building the
# three accounts once and copying their tables into each test's fresh index
# keeps the security matrix fast without weakening the hashing under test.
_ACCOUNTS_TEMPLATE: dict = {}


class Accounts:
    """ana: first account (admin); ben: second admin; kit: member.
    Each attribute is a test client already signed in (cookie session)."""

    def __init__(self, db_path: Path):
        tpl = _ACCOUNTS_TEMPLATE
        if not tpl:
            opener = new_client()
            r = opener.post("/api/users", json={"name": "ana", "password": PASSWORDS["ana"]})
            assert r.status_code == 200, r.data
            tokens = {"ana": self.login("ana").token}
            ana = self.client_for(tokens["ana"])
            for name, role in (("ben", "admin"), ("kit", "member")):
                r = ana.post("/api/users", json={"name": name, "password": PASSWORDS[name], "role": role})
                assert r.status_code == 200, r.data
                tokens[name] = self.login(name).token
            conn = sqlite3.connect(db_path)
            tpl["users"] = conn.execute("SELECT * FROM users").fetchall()
            tpl["sessions"] = conn.execute("SELECT * FROM sessions").fetchall()
            conn.close()
            tpl["tokens"] = tokens
        else:
            conn = sqlite3.connect(db_path)
            conn.executemany("INSERT INTO users VALUES (?,?,?,?,?)", tpl["users"])
            conn.executemany("INSERT INTO sessions VALUES (?,?,?,?,?,?)", tpl["sessions"])
            conn.commit()
            conn.close()
        self.ana = self.client_for(tpl["tokens"]["ana"])
        self.ben = self.client_for(tpl["tokens"]["ben"])
        self.kit = self.client_for(tpl["tokens"]["kit"])
        self.anon = new_client()

    @staticmethod
    def client_for(token: str):
        c = new_client()
        c.set_cookie(chitra.SESSION_COOKIE, token)
        c.token = token
        return c

    @staticmethod
    def login(name: str, password: str | None = None):
        c = new_client()
        r = c.post("/api/login", json={"name": name, "password": password or PASSWORDS[name]})
        assert r.status_code == 200, r.data
        c.token = r.get_json()["token"]
        return c

    def unlock(self, c, name: str = "ana"):
        r = c.post("/api/locked/unlock", json={"password": PASSWORDS[name]})
        assert r.status_code == 200, r.data
        return c


@pytest.fixture
def accounts(library) -> Accounts:
    return Accounts(library.db_path)


# ---------- small shared assertions ----------

def names(client, **query) -> list[str]:
    r = client.get("/api/media", query_string={"per_page": 200, **query})
    assert r.status_code == 200, (r.status_code, r.data[:200])
    return [i["name"] for i in r.get_json()["items"]]


@pytest.fixture
def listing():
    return names


# ---------- live server + browser (E2E, performance, accessibility) ----------

from live import LiveServer  # noqa: E402


@pytest.fixture
def live(tmp_path):
    """Factory: live(seed=callable(media_dir), env={...}) -> started LiveServer."""
    servers: list[LiveServer] = []

    def make(seed=support.seed_standard_library, env=None) -> LiveServer:
        s = LiveServer(tmp_path / f"server{len(servers)}", env=env)
        if seed:
            s.seeded = seed(s.media)
        servers.append(s)
        return s.start()

    yield make
    for s in servers:
        s.stop()


@pytest.fixture
def server(live) -> LiveServer:
    """The standard seeded library, started."""
    return live()


@pytest.fixture
def web(server, page):
    """A browser tab on the running web app, with console errors collected."""
    page.errors = []
    page.on("pageerror", lambda e: page.errors.append(str(e)))
    page.on("console", lambda m: page.errors.append(m.text) if m.type == "error" else None)
    page.set_default_timeout(15_000)
    page.goto(server.url + "/")
    page.wait_for_selector("#grid .tile")
    page.server = server
    return page
