"""A real chitra server process for end-to-end tests.

Starts `app.py` exactly as a user would (waitress, background scan, purge
loop, hash backfill) on a free local port, against a throwaway library, and
tears it down afterwards. Used by the web (Playwright) and HTTP journey
tests, and by the performance and accessibility checks.
"""
from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

SERVER = Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class LiveServer:
    def __init__(self, root: Path, env: dict | None = None):
        self.root = Path(root)
        self.media = self.root / "media"
        self.cache = self.root / "cache"
        self.media.mkdir(parents=True, exist_ok=True)
        roots = {Path(tempfile.gettempdir()).resolve(), Path("/tmp").resolve(), Path("/var/tmp").resolve()}
        assert any(r in self.media.resolve().parents for r in roots), "live server must use a temporary library"
        self.port = free_port()
        self.host = (env or {}).get("HOST", "127.0.0.1")
        self.url = f"http://{self.host}:{self.port}"
        self.log_path = self.root / "server.log"
        self.env = {
            **os.environ,
            "PHOTO_ROOT": str(self.media),
            "CACHE_DIR": str(self.cache),
            "HOST": self.host,
            "PORT": str(self.port),
            "CHITRA_READONLY": "0",
            "CLIP_WARM": "0",
            "THUMB_WARM": "0",
            "LOG_REQUESTS": "1",
            "GPU_BACKEND": os.environ.get("GPU_BACKEND", "cpu"),
            **(env or {}),
        }
        self.proc: subprocess.Popen | None = None

    # lifecycle
    def start(self, timeout: float = 60) -> "LiveServer":
        self._log = open(self.log_path, "ab")
        self.proc = subprocess.Popen([sys.executable, str(SERVER / "app.py")], cwd=SERVER,
                                     env=self.env, stdout=self._log, stderr=subprocess.STDOUT)
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"server exited early:\n{self.log()}")
            try:
                if httpx.get(self.url + "/api/health", timeout=2).status_code == 200:
                    self.wait_scan()
                    return self
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
        raise RuntimeError(f"server did not come up:\n{self.log()}")

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            # SIGTERM lets coverage (sigterm = True) save the server's data.
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        if getattr(self, "_log", None):
            self._log.close()

    def restart(self) -> "LiveServer":
        self.stop()
        return self.start()

    def log(self) -> str:
        try:
            return self.log_path.read_text(errors="replace")[-4000:]
        except OSError:
            return ""

    # helpers
    def http(self, token: str | None = None, **kw) -> httpx.Client:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return httpx.Client(base_url=self.url, headers=headers, timeout=60, **kw)

    def health(self) -> dict:
        return httpx.get(self.url + "/api/health", timeout=10).json()

    def wait_scan(self, timeout: float = 60) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            h = self.health()
            if not h["scan"]["running"]:
                return h
            time.sleep(0.1)
        raise TimeoutError("scan still running")

    def rescan(self, token: str | None = None) -> dict:
        with self.http(token) as c:
            r = c.post("/api/rescan")
            assert r.status_code == 200, r.text
        time.sleep(0.2)
        return self.wait_scan()

    def db(self, sql: str, args=()) -> list:
        """Run SQL against the live server's index (WAL: safe while it runs)."""
        import sqlite3
        conn = sqlite3.connect(self.cache / "index.db", timeout=10)
        try:
            rows = conn.execute(sql, args).fetchall()
            conn.commit()
            return rows
        finally:
            conn.close()

    def id(self, name: str) -> str:
        rows = self.db("SELECT id FROM media WHERE name = ?", (name,))
        assert rows, f"{name} not indexed"
        return rows[0][0]

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()
