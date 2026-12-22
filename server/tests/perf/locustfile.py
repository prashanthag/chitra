"""Load profile for a family library: people scrolling grids, opening photos,
and phones pre-flighting backups at the same time.

Not part of `make test-all` (a load test needs a human to pick the target
and read the curves). Run against a server you started yourself:

    cd server
    .venv/bin/locust -f tests/perf/locustfile.py --host http://127.0.0.1:8000 \
        --users 20 --spawn-rate 5 --run-time 2m --headless

With accounts enabled, set CHITRA_USER and CHITRA_PASSWORD.
"""
import os
import random

from locust import HttpUser, between, task


class Browser(HttpUser):
    """Someone scrolling the Photos grid and opening pictures."""
    wait_time = between(0.5, 2)

    def on_start(self):
        user, pw = os.environ.get("CHITRA_USER"), os.environ.get("CHITRA_PASSWORD")
        if user:
            r = self.client.post("/api/login", json={"name": user, "password": pw})
            self.client.headers["Authorization"] = f"Bearer {r.json()['token']}"
        self.ids = []

    @task(6)
    def scroll_feed(self):
        page = random.randint(1, 20)
        r = self.client.get(f"/api/media?page={page}&per_page=80&dated=1", name="/api/media (page)")
        if r.ok:
            self.ids = [i["id"] for i in r.json()["items"]] or self.ids
            for mid in self.ids[:24]:
                self.client.get(f"/api/media/{mid}/thumb?v=0", name="/api/media/[id]/thumb")

    @task(2)
    def open_photo(self):
        if self.ids:
            mid = random.choice(self.ids)
            self.client.get(f"/api/media/{mid}", name="/api/media/[id]")
            self.client.get(f"/api/media/{mid}/preview?v=0", name="/api/media/[id]/preview")

    @task(1)
    def browse_collections(self):
        self.client.get("/api/albums")
        self.client.get("/api/timeline")
        self.client.get("/api/cameras")


class Phone(HttpUser):
    """A phone's backup pre-flight: 200 files per check."""
    wait_time = between(5, 15)

    @task
    def preflight(self):
        files = [{"name": f"IMG_{random.randint(0, 99999):05d}.jpg", "size": random.randint(10**5, 10**7)}
                 for _ in range(200)]
        self.client.post("/api/upload/check", json={"files": files})
