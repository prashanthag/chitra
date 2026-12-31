"""Google Photos: send library items to a personal Google Photos account, and
bring photos from Google Photos into the library.

What Google allows decides the shape of this module (checked 2026-12):

* Sending uses the Library API with the `photoslibrary.appendonly` scope:
  original bytes, 50 items per create call, 10,000 requests a day, and the
  bytes count against the account's Google storage.
* No app may read a whole Google Photos library any more (the read scopes
  were removed on 2025-03-31). Two ways in are left:
  - a Google Takeout export: everything, original files plus JSON sidecars
    with the date, place, albums and favourites;
  - the Picker API: up to 2,000 hand-picked items at a time, but Google
    strips the location from photos and re-encodes videos.

app.py calls install(), which adds the /api/google routes. Everything app.py
owns is looked up through `ctx` at call time, because app.py runs as
__main__ and importing it here would load a second copy.
"""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import mimetypes
import os
import re
import secrets
import shutil
import sqlite3
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
import zlib
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from flask import jsonify, redirect, request

ctx = None      # the app module, set by install()

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
LIBRARY_URL = "https://photoslibrary.googleapis.com/v1"
PICKER_URL = "https://photospicker.googleapis.com/v1"
SCOPE_WHO = "openid"                # an opaque number: is it the same account as before?
SCOPE_SEND = "https://www.googleapis.com/auth/photoslibrary.appendonly"
SCOPE_PICK = "https://www.googleapis.com/auth/photospicker.mediaitems.readonly"

_GOOGLE_HOSTS = (".googleapis.com", ".googleusercontent.com", ".google.com")

GONE = "locked, deleted or no longer in the library"
BATCH_ITEMS = 50                    # Google's limit for one create call
BATCH_BYTES = 1 << 30               # and ours, so progress is saved regularly
RESUMABLE_FROM = 16 << 20           # bigger files go up in resumable chunks
CHUNK = 32 << 20                    # a multiple of Google's 256 KiB granularity
MAX_PHOTO = 200 * 1000 * 1000
MAX_VIDEO = 20 * 1000 * 1000 * 1000
QUOTA_WAIT = 3600                   # try again this long after the daily limit
RETRY_429 = (30, 60, 120)           # Google asks for at least 30 s
RETRY_5XX = (1, 2, 4, 8)
SPARE_DISK = 1 << 30                # never fill the library's disk completely
# Formats Google Photos lists as accepted, of those the library holds.
SENDABLE = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif", ".bmp",
            ".mp4", ".mov", ".m4v", ".mkv", ".avi", ".3gp"}


# Asking again does not help, and it is no single file's fault.
STOP = ("signed_out", "refused", "cancelled")


class GoogleError(Exception):
    """A request Google refused, or that never got through."""

    def __init__(self, message: str, status: int = 0, code: str = ""):
        super().__init__(message)
        self.status = status
        self.code = code            # one of STOP, 'quota', 'storage', or Google's own word


class Refused(Exception):
    """A request of ours that cannot be done: answered with `status`."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        -- What was, or is to be, sent to whose Google Photos. album_id 0 is
        -- "no album". Rows survive a restart: sending goes on where it stopped.
        CREATE TABLE IF NOT EXISTS google_exports (
            user_id INTEGER NOT NULL,
            media_id TEXT NOT NULL,
            album_id INTEGER NOT NULL DEFAULT 0,
            content_hash TEXT,              -- of the file that was sent
            status TEXT NOT NULL,           -- 'pending' | 'done' | 'failed' | 'skipped' | 'cancelled'
            error TEXT,
            google_id TEXT,
            queued_at REAL NOT NULL,
            done_at REAL,
            PRIMARY KEY (user_id, media_id, album_id)
        );
        CREATE INDEX IF NOT EXISTS idx_google_exports_status ON google_exports(user_id, status, album_id, queued_at);
        CREATE TABLE IF NOT EXISTS google_albums (
            user_id INTEGER NOT NULL,
            album_id INTEGER NOT NULL,
            google_album_id TEXT NOT NULL,
            PRIMARY KEY (user_id, album_id)
        );
        -- Picked items already brought in: picking one again downloads nothing.
        CREATE TABLE IF NOT EXISTS google_imports (
            user_id INTEGER NOT NULL,
            google_id TEXT NOT NULL,
            media_id TEXT NOT NULL,
            PRIMARY KEY (user_id, google_id)
        );
        -- Takeout photos that came in without their JSON: when the part of
        -- the export that has it is added later, they are completed, once.
        CREATE TABLE IF NOT EXISTS google_undetailed (content_hash TEXT PRIMARY KEY);
        """
    )


# ---------- Stored credentials ----------
# In a file of their own, readable by the server's user only: the index
# database gets copied around for backups and must not carry a key to
# somebody's Google account.

_store_lock = threading.RLock()
_refreshing: dict = defaultdict(threading.Lock)     # uid -> one refresh at a time
_access: dict = {}                  # (store path, uid) -> (access token, expires at)
_flows: dict = {}                   # state -> {uid, verifier, redirect_uri, expires}


def _store_path() -> Path:
    return ctx.CACHE_DIR / "google_photos.json"


def _load_store() -> dict:
    try:
        d = json.loads(_store_path().read_text())
    except (OSError, ValueError):
        d = {}
    d = d if isinstance(d, dict) else {}
    d.setdefault("client", {})
    d.setdefault("accounts", {})
    d.setdefault("people", {})      # uid -> whose Google account the history belongs to
    return d


def _save_store(d: dict) -> None:
    p = _store_path()
    tmp = p.with_name(p.name + ".tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(d, f)
    os.replace(tmp, p)


def _client() -> tuple[str, str] | None:
    c = _load_store()["client"]
    cid = os.environ.get("GOOGLE_CLIENT_ID") or c.get("id")
    sec = os.environ.get("GOOGLE_CLIENT_SECRET") or c.get("secret")
    return (cid, sec) if cid and sec else None


def _account(uid: int) -> dict | None:
    return _load_store()["accounts"].get(str(uid))


def _set_account(uid: int, account: dict | None) -> None:
    with _store_lock:
        d = _load_store()
        if account is None:
            d["accounts"].pop(str(uid), None)
        else:
            d["accounts"][str(uid)] = account
        _save_store(d)
        _access.pop((str(_store_path()), uid), None)


def _clear_history(uid: int) -> None:
    for t in ("google_exports", "google_albums", "google_imports"):
        ctx.db().execute(f"DELETE FROM {t} WHERE user_id = ?", (uid,))
    ctx.db().commit()


def forget_user(uid: int) -> None:
    """The account was deleted: stop its transfers and drop its Google sign-in."""
    for job in (_exports.get(uid), _picks.get(uid)):
        if job:
            job.cancel()
    old = _account(uid)
    _set_account(uid, None)
    with _store_lock:
        d = _load_store()
        if d["people"].pop(str(uid), None):
            _save_store(d)
    _clear_history(uid)
    if old:
        _revoke(old)


# ---------- HTTP ----------

def _origin(url: str) -> str:
    u = urllib.parse.urlsplit(url)
    return f"{u.scheme}://{u.netloc}"


def _trusted(url: str) -> bool:
    """May a Google token be sent to this address?"""
    if _origin(url) in {_origin(x) for x in (TOKEN_URL, LIBRARY_URL, PICKER_URL)}:
        return True
    u = urllib.parse.urlsplit(url)
    return u.scheme == "https" and ("." + (u.hostname or "")).endswith(_GOOGLE_HOSTS)


class _Redirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _trusted(newurl):
            raise GoogleError("Google sent an unexpected redirect", code)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_Redirects)


def _open(method: str, url: str, headers: dict | None = None, data=None, timeout: float = 120):
    """One request; a GoogleError unless the answer is 2xx."""
    if not _trusted(url):
        raise GoogleError("refusing to contact an address that is not Google's", 400)
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        return _opener.open(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        with e:
            raw = e.read(65536)
        msg, reason = "", ""
        try:
            err = json.loads(raw).get("error")
            if isinstance(err, dict):
                msg, reason = str(err.get("message") or ""), str(err.get("status") or "")
            elif err:
                reason = str(err)
        except (ValueError, AttributeError):
            pass
        raise GoogleError(msg or reason or f"HTTP {e.code}", e.code, reason) from None
    except (OSError, http.client.HTTPException, ValueError) as e:
        raise GoogleError(f"cannot reach Google ({getattr(e, 'reason', None) or e})") from None


def _read_json(resp) -> dict:
    with resp:
        try:
            raw = resp.read()
        except (OSError, http.client.HTTPException) as e:
            raise GoogleError(f"cannot reach Google ({e})") from None
    try:
        d = json.loads(raw or b"{}")
    except ValueError:
        raise GoogleError("Google sent an answer that could not be read") from None
    return d if isinstance(d, dict) else {}


def _form(url: str, fields: dict) -> dict:
    return _read_json(_open("POST", url, {"Content-Type": "application/x-www-form-urlencoded"},
                            urllib.parse.urlencode(fields).encode(), timeout=30))


def _token(uid: int) -> str:
    key = (str(_store_path()), uid)
    with _refreshing[uid]:
        while True:
            tok = _access.get(key)
            if tok and tok[1] > time.time() + 60:
                return tok[0]
            acc, client = _account(uid), _client()
            if not acc or not client:
                raise GoogleError("Connect Google Photos first", code="signed_out")
            try:
                d = _form(TOKEN_URL, {"client_id": client[0], "client_secret": client[1],
                                      "refresh_token": acc["refresh_token"], "grant_type": "refresh_token"})
            except GoogleError as e:
                if e.code == "invalid_grant":
                    with _store_lock:
                        if (_account(uid) or acc)["refresh_token"] != acc["refresh_token"]:
                            continue            # connected anew meanwhile
                        _set_account(uid, None)
                    raise GoogleError("Google ended the connection: connect again", code="signed_out") from None
                if 400 <= e.status < 500 and e.status != 429:
                    raise GoogleError(f"Google refused the client ID or secret ({e})", code="refused") from None
                raise
            if not d.get("access_token"):
                raise GoogleError("Google sent no access token")
            with _store_lock:
                if (_account(uid) or {}).get("refresh_token") != acc["refresh_token"]:
                    continue                    # the answer is for another connection
                _access[key] = (d["access_token"], time.time() + float(d.get("expires_in") or 3600))
            return d["access_token"]


def _call(job: "Job", method: str, url: str, headers: dict | None = None, data=None, timeout: float = 120):
    """An authorised request with Google's retry rules: 429 after 30 s and
    longer, 5xx and lost connections after 1 s and longer. `data` may be a
    function that returns a fresh body for each attempt."""
    n429 = n5xx = 0
    renewed = False
    while True:
        job.check()
        try:
            h = {**(headers or {}), "Authorization": f"Bearer {_token(job.uid)}"}
            return _open(method, url, h, data() if callable(data) else data, timeout)
        except GoogleError as e:
            if e.code in STOP:
                raise
            if e.status == 401 and not renewed:
                renewed = True
                _access.pop((str(_store_path()), job.uid), None)
                continue
            if e.status == 429:
                if n429 >= len(RETRY_429) or job.hurry:
                    raise GoogleError("Google's limit for today is reached", 429, "quota") from None
                job.sleep(RETRY_429[n429])
                n429 += 1
                continue
            if (e.status >= 500 or e.status == 0) and n5xx < (1 if job.hurry else len(RETRY_5XX)):
                job.sleep(RETRY_5XX[n5xx])
                n5xx += 1
                continue
            raise


def _call_json(job: "Job", method: str, url: str, body: dict | None = None) -> dict:
    data = None if body is None else json.dumps(body).encode()
    return _read_json(_call(job, method, url, {"Content-Type": "application/json"} if data else None, data))


# ---------- Background jobs ----------

class Job:
    """One background transfer; `info` is what the clients are shown."""

    def __init__(self, uid: int, **info):
        self.uid = uid
        self.info = {"state": "running", "error": None, **info}
        self.wake = threading.Event()
        self.stopped = False
        self.remade: set[int] = set()   # albums made anew at Google by this job
        self.hurry = False              # somebody waits for the answer: no long retries
        self.after: threading.Thread | None = None      # start when this one has ended
        self.thread: threading.Thread | None = None

    def start(self, target) -> "Job":
        def run():
            if self.after:
                self.after.join()
            try:
                self.check()
                with ctx.app.app_context():
                    target(self)
                self.info["state"] = "done"
            except GoogleError as e:
                self.info.update(state="cancelled" if e.code == "cancelled" else "error",
                                 error=None if e.code == "cancelled" else str(e), code=e.code or None)
            except Exception as e:
                print(f"[google] job failed: {type(e).__name__}: {e}")
                self.info.update(state="error", error=f"Stopped by an unexpected problem ({type(e).__name__})")
        self.thread = threading.Thread(target=run, daemon=True, name="google")
        self.thread.start()
        return self

    @property
    def active(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def cancel(self) -> None:
        self.stopped = True
        self.wake.set()

    def check(self) -> None:
        if self.stopped:
            raise GoogleError("cancelled", code="cancelled")

    def sleep(self, seconds: float) -> None:
        self.wake.wait(seconds)
        self.wake.clear()
        self.check()                    # after the clear, or it could swallow a cancel


_jobs_lock = threading.Lock()
_exports: dict[int, Job] = {}
_picks: dict[int, Job] = {}
_takeout: Job | None = None


# ---------- Sending to Google Photos ----------

def _chunks(items: list, n: int = 500):
    for i in range(0, len(items), n):
        yield items[i:i + n]


def queue_export(uid: int, ids: list[str], album_id: int, dry_run: bool) -> dict:
    """Queue items. Locked and trashed ones never go; items this account
    already got, unchanged, are not sent twice."""
    db = ctx.db()
    out = {"queued": 0, "bytes": 0, "already_sent": 0, "unsupported": 0, "unavailable": 0}
    now = time.time()
    ids = list(dict.fromkeys(ids))
    found = 0
    for chunk in _chunks(ids):
        marks = ",".join("?" * len(chunk))
        sent = {(r["media_id"], r["album_id"]): r for r in db.execute(
            f"SELECT * FROM google_exports WHERE user_id = ? AND media_id IN ({marks})", [uid, *chunk])}
        for m in db.execute(f"SELECT id, ext, size, content_hash FROM media WHERE id IN ({marks}) "
                            "AND trashed_at IS NULL AND private_to IS NULL", chunk).fetchall():
            found += 1
            if m["ext"].lower() not in SENDABLE:
                out["unsupported"] += 1
                continue
            old = sent.get((m["id"], album_id))
            if old and old["status"] == "pending":
                out["already_sent"] += 1
                continue
            if old and old["status"] == "done" and old["content_hash"] == m["content_hash"]:
                out["already_sent"] += 1
                continue
            # Already there, only not in this album yet: no bytes to send.
            there = any(k[0] == m["id"] and r["status"] == "done" and r["google_id"]
                        and r["content_hash"] == m["content_hash"] for k, r in sent.items())
            waiting = any(k[0] == m["id"] and r["status"] == "pending" for k, r in sent.items())
            if there and not album_id:
                out["already_sent"] += 1
                continue
            out["queued"] += 1
            out["bytes"] += 0 if there or waiting else (m["size"] or 0)
            if not dry_run:
                db.execute("INSERT OR REPLACE INTO google_exports (user_id, media_id, album_id, content_hash, "
                           "status, queued_at) VALUES (?, ?, ?, ?, 'pending', ?)",
                           (uid, m["id"], album_id, m["content_hash"], now))
    out["unavailable"] = len(ids) - found
    if not dry_run:
        db.commit()
    return out


def start_export(uid: int) -> None:
    with _jobs_lock:
        job = _exports.get(uid)
        if job and job.active and not job.stopped:
            job.wake.set()              # waiting for the daily limit: try now
            return
        new = _exports[uid] = Job(uid, current=None)
        new.after = job.thread if job else None     # two would send things twice
        new.start(_run_export)


def cancel_export(uid: int, drop: bool) -> None:
    """Stop sending; with `drop`, give up what is waiting. Those rows are
    marked at once, so sending them again counts as new, and are deleted by
    the next job: one may be on its way right now and still become 'done'."""
    if drop:
        ctx.db().execute("UPDATE google_exports SET status = 'cancelled' WHERE user_id = ? AND status = 'pending'", (uid,))
        ctx.db().commit()
    job = _exports.get(uid)
    if job and job.active:
        job.cancel()
        job.thread.join(5)


def resume_exports() -> None:
    """At startup: go on with what a restart interrupted."""
    with ctx.app.app_context():
        uids = [r[0] for r in ctx.db().execute("SELECT DISTINCT user_id FROM google_exports WHERE status = 'pending'")]
    for uid in uids:
        if _account(uid):
            start_export(uid)


def _run_export(job: Job) -> None:
    ctx.db().execute("DELETE FROM google_exports WHERE user_id = ? AND status = 'cancelled'", (job.uid,))
    ctx.db().commit()
    while True:
        job.check()
        try:
            if not _export_batch(job):
                # Something may have been queued while the last look was made.
                with _jobs_lock:
                    if not _next_pending(job.uid):
                        job.stopped = True          # a new start makes a new job
                        return
        except GoogleError as e:
            if e.code != "quota":
                raise
            job.info.update(state="waiting", error=str(e))
            job.sleep(QUOTA_WAIT)
            job.info.update(state="running", error=None)


def _next_pending(uid: int) -> list:
    db = ctx.db()
    first = db.execute("SELECT album_id FROM google_exports WHERE user_id = ? AND status = 'pending' "
                       "ORDER BY queued_at, album_id LIMIT 1", (uid,)).fetchone()
    if not first:
        return []
    return db.execute("SELECT media_id, album_id FROM google_exports WHERE user_id = ? AND status = 'pending' "
                      "AND album_id = ? ORDER BY queued_at, media_id LIMIT ?",
                      (uid, first["album_id"], BATCH_ITEMS)).fetchall()


def _mark(uid: int, mid: str, album_id: int, status: str, error: str | None = None,
          google_id: str | None = None, chash: str | None = None) -> None:
    ctx.db().execute(
        "UPDATE google_exports SET status = ?, error = ?, google_id = COALESCE(?, google_id), "
        "content_hash = COALESCE(?, content_hash), done_at = ? WHERE user_id = ? AND media_id = ? AND album_id = ?",
        (status, error, google_id, chash, time.time(), uid, mid, album_id))
    ctx.db().commit()


def _export_batch(job: Job) -> bool:
    """Send the next up to 50 items; False when nothing is left."""
    db, uid = ctx.db(), job.uid
    rows = _next_pending(uid)
    if not rows:
        return False
    album_id = rows[0]["album_id"]
    send, there, total = [], [], 0
    may_go = _may_go([r["media_id"] for r in rows])
    for r in rows:
        mid = r["media_id"]
        m = db.execute("SELECT path, kind, content_hash FROM media WHERE id = ?", (mid,)).fetchone()
        p = ctx._library_file(m["path"]) if m and mid in may_go else None
        if p is None:
            _mark(uid, mid, album_id, "skipped", GONE)
            continue
        size = p.stat().st_size
        if size == 0 or size > (MAX_PHOTO if m["kind"] == "photo" else MAX_VIDEO):
            _mark(uid, mid, album_id, "failed", "empty file" if size == 0 else "larger than Google Photos accepts")
            continue
        old = db.execute("SELECT google_id FROM google_exports WHERE user_id = ? AND media_id = ? "
                         "AND google_id IS NOT NULL AND content_hash IS ? LIMIT 1",
                         (uid, mid, m["content_hash"])).fetchone()
        if old and not album_id:
            _mark(uid, mid, 0, "done", google_id=old["google_id"])
            continue
        if old:
            there.append((mid, old["google_id"]))
            continue
        if send and total + size > BATCH_BYTES:
            break                       # the rest goes in the next batch
        total += size
        send.append((mid, p, m["content_hash"]))
    if not send and not there:
        return True
    galbum = _google_album(job, album_id) if album_id else None
    if album_id and galbum is None:
        for mid in [x[0] for x in send] + [x[0] for x in there]:
            _mark(uid, mid, album_id, "skipped", "the album no longer exists")
        return True
    if there:
        _add_to_album(job, album_id, galbum, there)
    if send:
        _send_files(job, album_id, galbum, send)
    return True


def _may_go(ids: list[str]) -> set[str]:
    """Which of these may leave right now: not locked, not in the trash.
    With a connection of its own: the uploading threads ask too."""
    conn = sqlite3.connect(ctx.DB_PATH, timeout=30.0)
    try:
        marks = ",".join("?" * len(ids))
        return {r[0] for r in conn.execute(f"SELECT id FROM media WHERE id IN ({marks}) AND trashed_at IS NULL "
                                           "AND private_to IS NULL", ids)}
    finally:
        conn.close()


def _forget_album(job: Job, album_id: int) -> None:
    """The Google album is gone: make a new one, with all that was in it.
    Once per job, so that a misunderstanding cannot go round in circles."""
    job.remade.add(album_id)
    db = ctx.db()
    db.execute("DELETE FROM google_albums WHERE user_id = ? AND album_id = ?", (job.uid, album_id))
    db.execute("UPDATE google_exports SET status = 'pending' WHERE user_id = ? AND album_id = ? AND status = 'done'",
               (job.uid, album_id))
    db.commit()


def _add_to_album(job: Job, album_id: int, galbum: str, there: list) -> None:
    """Put items Google already has into an album. Google refuses all of
    them when one was deleted there, so after a refusal each goes alone."""
    db, uid = ctx.db(), job.uid
    url = f"{LIBRARY_URL}/albums/{urllib.parse.quote(galbum, safe='')}:batchAddMediaItems"

    def add(part) -> bool:
        try:
            _call_json(job, "POST", url, {"mediaItemIds": [gid for _, gid in part]})
        except GoogleError as e:
            if e.status not in (400, 404):
                raise
            return False
        for mid, gid in part:
            _mark(uid, mid, album_id, "done", google_id=gid)
        return True

    if add(there):
        return
    gone = [x for x in there if not add([x])] if len(there) > 1 else there
    if len(gone) == len(there) > 1 and album_id not in job.remade:
        _forget_album(job, album_id)    # none fits: it is the album that is gone
        return
    # Deleted in Google Photos: the next round sends the files again.
    db.executemany("UPDATE google_exports SET google_id = NULL WHERE user_id = ? AND google_id = ?",
                   [(uid, gid) for _, gid in gone])
    db.commit()


def _send_files(job: Job, album_id: int, galbum: str | None, send: list) -> None:
    uid = job.uid

    def upload(item):
        try:
            if not _may_go([item[0]]):
                return GoogleError(GONE, code="gone")
            job.info["current"] = item[1].name
            return _upload_bytes(job, item[1])
        except GoogleError as e:
            return e
        except OSError as e:
            return GoogleError(f"cannot read the file ({e.strerror or e})", 400)

    # Bytes may go up side by side; only the create call may not.
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(upload, send))
    job.check()
    ready, stop = [], None
    for (mid, p, chash), res in zip(send, results):
        if not isinstance(res, GoogleError):
            ready.append((mid, p, chash, res))
        elif res.code == "gone":
            _mark(uid, mid, album_id, "skipped", GONE)
        elif 400 <= res.status < 500 and res.status not in (401, 403, 429):
            _mark(uid, mid, album_id, "failed", str(res))
        else:
            stop = res                  # not this file's fault: it stays pending
    if ready:
        _create_items(job, album_id, galbum, ready)
    if stop:
        raise stop


def _create_items(job: Job, album_id: int, galbum: str | None, ready: list) -> None:
    uid = job.uid

    def body() -> bytes:
        # Built anew for every attempt: between two of them, minutes apart,
        # a photo can be locked. Uploaded bytes that no item is made of are
        # visible to nobody and expire.
        ok = _may_go([r[0] for r in ready])
        for r in [r for r in ready if r[0] not in ok]:
            ready.remove(r)
            gone.append(r[0])
        if not ready:
            raise GoogleError(GONE, 400, "gone")
        d = {"newMediaItems": [{"simpleMediaItem": {"fileName": ctx._download_name(p)[:255], "uploadToken": tok}}
                               for _, p, _, tok in ready]}
        if galbum:
            d["albumId"] = galbum
        return json.dumps(d).encode()

    gone: list[str] = []
    d: dict = {}
    while True:
        try:
            d = _read_json(_call(job, "POST", f"{LIBRARY_URL}/mediaItems:batchCreate",
                                 {"Content-Type": "application/json"}, body))
        except GoogleError as e:
            if e.code == "gone":
                pass
            elif e.status not in (400, 404):
                raise
            elif galbum and album_id not in job.remade:
                _forget_album(job, album_id)
                galbum = _google_album(job, album_id)
                if galbum:
                    continue
                gone += [r[0] for r in ready]
                ready = []
            else:
                for mid, *_ in ready:
                    _mark(uid, mid, album_id, "failed", str(e))
                ready = []
        break
    for mid in gone:
        _mark(uid, mid, album_id, "skipped", GONE)
    by_token = {r.get("uploadToken"): r for r in d.get("newMediaItemResults") or [] if isinstance(r, dict)}
    full = None
    for mid, _p, chash, tok in ready:
        r = by_token.get(tok) or {}
        gid = (r.get("mediaItem") or {}).get("id")
        status = r.get("status") or {}
        if gid:
            _mark(uid, mid, album_id, "done", google_id=gid, chash=chash)
        elif status.get("code") == 8:   # RESOURCE_EXHAUSTED: the account is full
            full = status.get("message") or "Google storage is full"
        else:
            _mark(uid, mid, album_id, "failed", str(status.get("message") or "Google did not accept this file"))
    if full:
        raise GoogleError(f"Google Photos has no room left: {full}", code="storage")


def _google_album(job: Job, album_id: int) -> str | None:
    """The Google album that mirrors one of ours, made on first use."""
    db = ctx.db()
    r = db.execute("SELECT google_album_id FROM google_albums WHERE user_id = ? AND album_id = ?",
                   (job.uid, album_id)).fetchone()
    a = db.execute("SELECT name FROM albums WHERE id = ? AND private_to IS NULL", (album_id,)).fetchone()
    if not a:
        return None
    if r:
        return r["google_album_id"]
    gid = _call_json(job, "POST", f"{LIBRARY_URL}/albums", {"album": {"title": a["name"][:500]}}).get("id")
    if not gid:
        raise GoogleError("Google did not create the album")
    db.execute("INSERT OR REPLACE INTO google_albums (user_id, album_id, google_album_id) VALUES (?, ?, ?)",
               (job.uid, album_id, gid))
    db.commit()
    return gid


def _upload_bytes(job: Job, p: Path) -> str:
    """Upload one file; returns Google's upload token."""
    size = p.stat().st_size
    mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
    url = f"{LIBRARY_URL}/uploads"
    if size <= RESUMABLE_FROM:
        with _call(job, "POST", url, {"Content-Type": "application/octet-stream",
                                      "X-Goog-Upload-Content-Type": mime,
                                      "X-Goog-Upload-Protocol": "raw"}, p.read_bytes(), timeout=300) as r:
            return _upload_token(r)
    for _ in range(3):
        tok = _upload_resumable(job, p, size, mime, url)
        if tok:
            return tok
    raise GoogleError("Google closed the upload", 503)


def _upload_resumable(job: Job, p: Path, size: int, mime: str, url: str) -> str | None:
    """None when the upload is over but its token got lost: begin again."""
    with _call(job, "POST", url, {"Content-Length": "0", "X-Goog-Upload-Command": "start",
                                  "X-Goog-Upload-Content-Type": mime, "X-Goog-Upload-Protocol": "resumable",
                                  "X-Goog-Upload-Raw-Size": str(size)}, b"") as r:
        session = r.headers.get("X-Goog-Upload-URL") or ""
        grain = int(r.headers.get("X-Goog-Upload-Chunk-Granularity") or 262144)
    step = max(grain, CHUNK - CHUNK % grain)
    offset, tries = 0, 0
    with p.open("rb") as f:
        while True:
            job.check()
            f.seek(offset)
            data = f.read(min(step, size - offset))
            last = offset + len(data) >= size       # also with nothing left but the finish
            if not data and not last:
                raise GoogleError("the file changed while it was being sent", 400)
            try:
                with _open("POST", session, {"Authorization": f"Bearer {_token(job.uid)}",
                                             "Content-Type": "application/octet-stream",
                                             "X-Goog-Upload-Command": "upload, finalize" if last else "upload",
                                             "X-Goog-Upload-Offset": str(offset)}, data, timeout=300) as r:
                    if last:
                        return _upload_token(r)
                offset += len(data)
                tries = 0
            except GoogleError as e:
                if e.code in STOP or tries >= len(RETRY_5XX):
                    raise
                if e.status == 401:
                    _access.pop((str(_store_path()), job.uid), None)
                job.sleep(RETRY_429[0] if e.status == 429 else RETRY_5XX[tries])
                tries += 1
                # Ask how much arrived and go on from there.
                with _call(job, "POST", session, {"Content-Length": "0", "X-Goog-Upload-Command": "query"}, b"") as r:
                    if (r.headers.get("X-Goog-Upload-Status") or "active") != "active":
                        return None
                    offset = int(r.headers.get("X-Goog-Upload-Size-Received") or 0)


def _upload_token(resp) -> str:
    try:
        tok = resp.read(65536).decode("utf-8", "replace").strip()
    except (OSError, http.client.HTTPException) as e:
        raise GoogleError(f"cannot reach Google ({e})") from None
    if not tok:
        raise GoogleError("Google sent no upload token", 503)
    return tok


# ---------- Putting a file from Google into the library ----------

def _staging() -> Path:
    d = ctx.MEDIA_ROOT / "uploads" / ".incoming"        # hidden: the scanner skips it
    d.mkdir(parents=True, exist_ok=True)
    return d


def _need_room(size: int) -> None:
    if shutil.disk_usage(ctx.MEDIA_ROOT).free < size + SPARE_DISK:
        raise GoogleError("Not enough free space on the library's disk")


def _same_shot(name: str, taken: float | None, width, height):
    """An item with this name taken at the same second, at least as large:
    Google's copy of it (compressed, or without its location) is not wanted
    beside the original."""
    if not taken:
        return None
    for r in ctx.db().execute("SELECT id, trashed_at, width, height FROM media WHERE name = ? "
                              "AND taken_at BETWEEN ? AND ?", (name, taken - 1.5, taken + 1.5)):
        if width and height and r["width"] and r["height"] and r["width"] * r["height"] >= width * height:
            return r
    return None


def store_file(tmp: Path, name: str, *, taken: float | None = None, lat=None, lng=None,
               original_name: str | None = None) -> tuple[str, str]:
    """File a downloaded or extracted item; returns ('added' | 'duplicate' |
    'in_trash', id). What the file itself says about date, place and camera
    wins over what Google said. `tmp` is moved or left for the caller."""
    db = ctx.db()
    name = Path(name).name.lstrip(".") or f"google{tmp.suffix}"
    kind = ctx.classify(Path(name).suffix)
    size = tmp.stat().st_size
    chash = ctx.quick_hash_file(tmp)
    exif = ctx.extract_exif(tmp, kind, mtime_fallback=False)
    exif_taken = exif.get("taken_at") or taken
    if exif.get("lat") is None and lat is not None:
        exif["lat"], exif["lng"] = lat, lng
    width, height = exif.get("width"), exif.get("height")
    if kind == "photo":
        try:
            with ctx.Image.open(tmp) as im:
                width, height = im.size
        except Exception:
            width = height = None
    # The scanner falls back to the file date, so it carries the capture date.
    if exif_taken:
        try:
            os.utime(tmp, (exif_taken, exif_taken))
        except (OSError, OverflowError, ValueError):
            pass
    root = ctx.MEDIA_ROOT
    if exif_taken:
        t = time.localtime(exif_taken)
        sub = ctx.organized_dir(exif.get("make"), exif.get("model"), exif_taken) \
            or f"Google Photos/{t.tm_year}/{time.strftime('%m-%b', t)}"
    else:
        sub = "Google Photos/Unknown date"
    dest_dir = root / sub
    if not ctx._inside_library(dest_dir):
        dest_dir = root / "uploads" / time.strftime("%Y-%m-%d")
    with ctx._upload_lock:
        dup = ctx._find_duplicate(name, size, chash)
        if dup:
            return "duplicate", dup
        r = db.execute("SELECT id FROM media WHERE content_hash = ? AND trashed_at IS NOT NULL LIMIT 1",
                       (chash,)).fetchone()
        if r:
            return "in_trash", r["id"]
        # Only for what the picker gives: a Takeout file is the original, and
        # may replace just such a copy.
        r = _same_shot(original_name, exif_taken, width, height) if original_name else None
        if r:
            return ("in_trash" if r["trashed_at"] else "duplicate"), r["id"]
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = ctx._free_dest(dest_dir, name)
        ctx._claim_path(db, dest)
        try:
            tmp.rename(dest)
            mid = ctx._index_upload(dest, kind, exif_taken, width, height, exif, exif.get("make"),
                                    exif.get("model"), chash, None, "Google Photos")
        except Exception:
            db.rollback()
            raise
    return "added", mid


# ---------- Picking a few items (Picker API) ----------

def _seconds(v, default: float) -> float:
    try:
        return float(str(v).rstrip("s"))
    except ValueError:
        return default


def start_pick(uid: int) -> str:
    """Open a picker session; returns the address where the user picks."""
    job = Job(uid, state="picking", total=0, done=0, added=0, duplicate=0, in_trash=0,
              failed=0, errors=[], current=None)
    job.hurry = True
    s = _call_json(job, "POST", f"{PICKER_URL}/sessions", {})
    job.hurry = False
    if not s.get("id") or not str(s.get("pickerUri", "")).startswith("https://"):
        raise GoogleError("Google did not open its photo picker")
    with _jobs_lock:
        old = _picks.get(uid)
        if old and old.active:
            old.cancel()
            job.after = old.thread
        _picks[uid] = job
        job.start(lambda j: _run_pick(j, s))
    return s["pickerUri"].rstrip("/") + "/autoclose"


def _run_pick(job: Job, session: dict) -> None:
    sid = urllib.parse.quote(str(session["id"]), safe="")
    try:
        poll = session.get("pollingConfig") or {}
        end = time.time() + min(_seconds(poll.get("timeoutIn"), 1800), 86400)
        while not session.get("mediaItemsSet"):
            if time.time() > end:
                raise GoogleError("Nothing was picked in time")
            job.sleep(max(_seconds(poll.get("pollInterval"), 5), 0.01))
            session = _call_json(job, "GET", f"{PICKER_URL}/sessions/{sid}")
            poll = session.get("pollingConfig") or poll
        job.info["state"] = "running"
        # Counted first, then fetched page by page: the download addresses
        # are good for an hour only, and 2,000 videos take longer.
        pages, page = [""], ""
        while True:
            items, page = _picked_page(job, sid, page)
            job.info["total"] += len(items)
            if not page:
                break
            pages.append(page)
        for page in pages:
            for item in _picked_page(job, sid, page)[0]:
                job.check()
                try:
                    try:
                        outcome = _import_picked(job, item)
                    except GoogleError as e:
                        if e.status != 403:
                            raise
                        fresh = [i for i in _picked_page(job, sid, page)[0] if i.get("id") == item.get("id")]
                        if not fresh:
                            raise
                        outcome = _import_picked(job, fresh[0])
                    job.info[outcome] += 1
                except Exception as e:
                    if isinstance(e, GoogleError) and (e.code in STOP or e.status in (0, 401, 429) or e.status >= 500):
                        raise               # not this item's fault
                    ctx.db().rollback()
                    _note_failure(job, (item.get("mediaFile") or {}).get("filename"), str(e) or type(e).__name__)
                job.info["done"] += 1
    finally:
        try:                            # Google asks for sessions to be closed
            _open("DELETE", f"{PICKER_URL}/sessions/{sid}",
                  {"Authorization": f"Bearer {_token(job.uid)}"}, timeout=15).close()
        except GoogleError:
            pass


def _picked_page(job: Job, sid: str, page: str) -> tuple[list, str]:
    q = urllib.parse.urlencode({"sessionId": urllib.parse.unquote(sid), "pageSize": 100,
                                **({"pageToken": page} if page else {})})
    d = _call_json(job, "GET", f"{PICKER_URL}/mediaItems?{q}")
    return [i for i in d.get("mediaItems") or [] if isinstance(i, dict)], d.get("nextPageToken") or ""


def _note_failure(job: Job, name, why: str) -> None:
    job.info["failed"] += 1
    if len(job.info["errors"]) < 50:
        job.info["errors"].append(f"{name or 'unnamed'}: {why}")


_MIME_EXT = {"image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif", "image/webp": ".webp",
             "image/heic": ".heic", "image/heif": ".heif", "image/bmp": ".bmp", "video/mp4": ".mp4",
             "video/quicktime": ".mov", "video/webm": ".webm", "video/3gpp": ".3gp", "video/x-matroska": ".mkv"}


def _import_picked(job: Job, item: dict) -> str:
    db = ctx.db()
    gid, f = str(item.get("id") or ""), item.get("mediaFile") or {}
    r = db.execute("SELECT m.id, m.trashed_at FROM google_imports i JOIN media m ON m.id = i.media_id "
                   "WHERE i.user_id = ? AND i.google_id = ?", (job.uid, gid)).fetchone()
    if r:
        return "in_trash" if r["trashed_at"] else "duplicate"
    video = item.get("type") == "VIDEO"
    if video:
        st = ((f.get("mediaFileMetadata") or {}).get("videoMetadata") or {}).get("processingStatus")
        if st and st != "READY":
            raise GoogleError("Google is still processing this video", 400)
    if not f.get("baseUrl"):
        raise GoogleError("Google gave no download address", 400)
    original = Path(str(f.get("filename") or f"google-{gid[:12]}")).name
    job.info["current"] = original
    tmp = _staging() / f"{uuid.uuid4().hex}.part"
    try:
        for attempt in range(4):
            try:
                with _call(job, "GET", f["baseUrl"] + ("=dv" if video else "=d"), timeout=300) as r:
                    mime = (r.headers.get("Content-Type") or f.get("mimeType") or "").split(";")[0].strip().lower()
                    want = r.headers.get("Content-Length")
                    _need_room(int(want or 0))
                    with tmp.open("wb") as out:
                        while buf := r.read(1 << 20):
                            job.check()
                            out.write(buf)
                if want and tmp.stat().st_size != int(want):
                    raise OSError("the download broke off")
                break
            except (OSError, ValueError, http.client.HTTPException) as e:
                if attempt == 3:
                    raise GoogleError(f"download failed ({e})", 400) from None
                job.sleep(RETRY_5XX[attempt])
        # A re-encoded .MOV arrives as MP4: name it for what it is.
        name, ext = original, _MIME_EXT.get(mime)
        if ctx.classify(Path(name).suffix) != ("video" if video else "photo") or (video and ext):
            if not ext:
                raise GoogleError(f"unsupported format {mime or 'unknown'}", 400)
            if Path(name).suffix.lower() != ext:
                name = Path(name).stem + ext
        named = tmp.with_suffix(Path(name).suffix.lower())
        tmp.rename(named)
        tmp = named
        outcome, mid = store_file(tmp, name, taken=ctx.parse_exif_datetime(item.get("createTime")),
                                  original_name=original)
        db.execute("INSERT OR REPLACE INTO google_imports (user_id, google_id, media_id) VALUES (?, ?, ?)",
                   (job.uid, gid, mid))
        db.commit()
        return outcome
    finally:
        tmp.unlink(missing_ok=True)


# ---------- Google Takeout ----------

_ARCHIVE = re.compile(r"^[\w][\w .()+\-]{0,180}\.(zip|tgz|tar\.gz)$", re.I)
# "Google Photos" as Takeout names it in the account's language.
_PHOTOS_DIR = re.compile(r"google.*(photo|foto|фото|フォト|相|포토|zdj|φωτο|รูป)", re.I)
# The per-year folders are not albums, whatever the language.
_YEAR_DIR = re.compile(r"^(photos? (from|de|du)|fotos? (von|de|del|dal|uit|från|fra|z)|foto's uit|foto del|zdjęcia z(?: roku)?)"
                       r"\s+(19|20)\d\d$", re.I)
_EDITED = re.compile(r"-(edited|bearbeitet|modifié|editado|editada|modificato|bewerkt|edytowane|redigerad|"
                     r"redigeret|изменено|編集済み)(?=(\(\d+\))?\.[^.]+$)", re.I)
_SUFFIX = ".supplemental-metadata"
_NUM = re.compile(r"\((\d+)\)$")


def takeout_dir() -> Path:
    return ctx.MEDIA_ROOT / ".google-takeout"          # hidden: the scanner skips it


def archives() -> list[dict]:
    d = takeout_dir()
    out = []
    if d.is_dir():
        for p in sorted(d.iterdir()):
            whole = p.name.removesuffix(".part")
            if p.is_file() and not p.is_symlink() and _ARCHIVE.match(whole):
                out.append({"name": whole, "size": p.stat().st_size, "complete": whole == p.name})
    return out


def _plain(s: str) -> str:
    """Takeout replaces characters a file name cannot have."""
    return re.sub(r"[^\w.\- ]", "_", s)


class Sidecars:
    """The JSON files next to the media of one Takeout folder. Google cuts
    long names to 46 characters, moves a "(1)" behind the extension, and may
    put a photo and its JSON into different archives."""

    def __init__(self):
        self.by_num: dict[int, dict[str, list[dict]]] = {}

    def add(self, filename: str, data: dict) -> None:
        raw = filename[:-5]             # without .json
        m = _NUM.search(raw)
        num = int(m.group(1)) if m else 0
        same = self.by_num.setdefault(num, {}).setdefault(raw[:m.start()] if m else raw, [])
        if data not in same:
            same.append(data)

    @staticmethod
    def _one(found: list[dict]) -> dict:
        """Different JSONs under one name (parts of two exports without
        their own names): whose they are is not known, so no date or place
        is taken from them, but a lock or a deletion counts."""
        if len(found) == 1:
            return found[0]
        return {"conflict": True, **{k: any(f.get(k) for f in found) for k in ("inLockedFolder", "trashed", "damaged")}}

    def _exact(self, name: str, num: int) -> dict | None:
        names = self.by_num.get(num)
        if not names:
            return None
        full = name + _SUFFIX
        for n in (len(name), *range(len(full), len(name), -1)):
            if full[:n] in names:
                return self._one(names[full[:n]])
        # The name itself is cut short. Other long names begin the same: the
        # title tells them apart (the media file's own name may be cut too).
        for n in range(len(name) - 1, 39, -1):
            fits = [d for d in names.get(name[:n], ())
                    if not d.get("title") or _plain(str(d["title"])).startswith(_plain(os.path.splitext(name)[0]))]
            exact = [d for d in fits if _plain(str(d.get("title") or "")) == _plain(name)]
            if fits:
                return self._one(exact or fits)
        return None

    def find(self, name: str) -> dict | None:
        for n in dict.fromkeys((name, _EDITED.sub("", name))):
            stem, ext = os.path.splitext(n)
            m = _NUM.search(stem)
            # "IMG(1).jpg" goes with "IMG.jpg(1).json", but a file may really
            # be called "IMG(1).jpg".
            for key, num in ([(stem[:m.start()] + ext, int(m.group(1)))] if m else []) + [(n, 0)]:
                d = self._exact(key, num)
                if d:
                    return d
            # The film part of a live photo shares the picture's JSON.
            if ctx.classify(ext) == "video":
                key, num = (stem[:m.start()], int(m.group(1))) if m else (stem, 0)
                for e in (".HEIC", ".heic", ".JPG", ".jpg", ".JPEG", ".jpeg"):
                    d = self._exact(key + e, num)
                    if d:
                        return d
        return None


def _facts(d: dict) -> dict:
    """What we use of a photo's JSON; tolerant of anything missing or odd."""
    def num(x):
        try:
            v = float(x)
            return v if v == v and abs(v) != float("inf") else None
        except (TypeError, ValueError):
            return None
    out = {"title": d.get("title")}
    t = d.get("photoTakenTime")
    taken = num(t.get("timestamp")) if isinstance(t, dict) else None
    # Between 1826 and 2100; anything else is no date (and breaks localtime).
    out["taken"] = taken if taken is not None and -4544640000 < taken < 4102444800 else None
    for key in ("geoData", "geoDataExif"):
        geo = d.get(key)
        if isinstance(geo, dict):
            lat, lng = num(geo.get("latitude")), num(geo.get("longitude"))
            if lat is not None and lng is not None and (lat or lng) and abs(lat) <= 90 and abs(lng) <= 180:
                out["lat"], out["lng"] = lat, lng
                break
    for key in ("favorited", "archived", "trashed", "inLockedFolder"):
        out[key] = d.get(key) is True
    return out


# "takeout-20260101T000000Z-001.zip": the parts of one export share the
# time. A name without it says nothing, and such archives count as one export.
_EXPORT = re.compile(r"^takeout-\d{8}T\d{6}Z", re.I)
_LOCKED_DIR = re.compile(r"^(locked folder|gesperrter ordner|dossier verrouillé|carpeta privada|cartella bloccata|"
                         r"pasta trancada|vergrendelde map)$", re.I)


def _entries(path: Path):
    """(name, size, open function) of every file in an archive, in order;
    size -1 for a link, which has no content of its own."""
    def clean(n: str) -> str:           # a name that is not UTF-8
        return n.encode("utf-8", "replace").decode()
    if path.name.lower().endswith(".zip"):
        with zipfile.ZipFile(path) as z:
            for i in z.infolist():
                if not i.is_dir():
                    yield clean(i.filename), i.file_size, lambda i=i: z.open(i)
    else:
        with tarfile.open(path, "r:gz") as t:
            for m in t:
                if m.isfile():
                    yield clean(m.name), m.size, lambda m=m: t.extractfile(m)
                elif not m.isdir():
                    yield clean(m.name), -1, None


_ARCHIVE_ERRORS = (zipfile.BadZipFile, tarfile.TarError, zlib.error, EOFError, OSError, RuntimeError,
                   NotImplementedError)


def _place(name: str) -> tuple[str, str, str] | None:
    """(folder key, folder name, file name) of an entry of the Google Photos
    part of an export; None for anything else."""
    parts = [p for p in name.replace("\\", "/").split("/") if p not in ("", ".")]
    if ".." in parts or not any(_PHOTOS_DIR.search(p) for p in parts[:-1]):
        return None
    return "/".join(parts[:-1]), parts[-2], parts[-1]


def start_takeout(uid: int) -> None:
    global _takeout
    with _jobs_lock:
        if _takeout and _takeout.active:
            raise Refused("An import is already running", 409)
        if not any(a["complete"] for a in archives()):
            raise Refused("Add a Takeout archive (.zip or .tgz) first")
        _takeout = Job(uid, total=0, done=0, added=0, duplicate=0, in_trash=0, failed=0, errors=[],
                       skipped_trashed=0, skipped_locked=0, no_details=0, outside=0, unsupported={}, albums=0,
                       current=None).start(_run_takeout)


def _run_takeout(job: Job) -> None:
    info = job.info
    files = [takeout_dir() / a["name"] for a in archives() if a["complete"]]
    # First every JSON of every part: a photo's details may be in another one.
    # Keys begin with the export, so that two people's do not mix.
    sidecars: dict[str, Sidecars] = defaultdict(Sidecars)
    titles: dict[str, str] = {}
    reported: set[Path] = set()

    def export_of(path: Path) -> str:
        m = _EXPORT.match(path.name)
        return m.group(0).lower() if m else ""

    # Exports of which a part is still arriving or cannot be read to its end.
    incomplete = {export_of(Path(a["name"])) for a in archives() if not a["complete"]}
    for path in files:
        info["current"] = f"Reading {path.name}"
        try:
            for name, size, opener in _entries(path):
                job.check()
                at = _place(name)
                if not at:
                    info["outside"] += ctx.classify(Path(name).suffix) is not None
                    continue
                key, base = f"{export_of(path)}/{at[0]}", at[2]
                if not base.lower().endswith(".json"):
                    info["total"] += ctx.classify(Path(base).suffix) is not None
                    continue
                if not 0 <= size <= 1 << 20:
                    continue
                try:
                    with opener() as f:
                        d = json.loads(f.read())
                except (ValueError, RecursionError, *_ARCHIVE_ERRORS):
                    # It might have said "locked": its photo is held back.
                    sidecars[key].add(base, {"damaged": True})
                    continue
                if not isinstance(d, dict):
                    continue
                if "photoTakenTime" in d or "geoData" in d:
                    sidecars[key].add(base, _facts(d))
                elif isinstance(d.get("title"), str) and d["title"].strip() and not _YEAR_DIR.match(d["title"].strip()):
                    titles[key] = d["title"].strip()[:200]
        except _ARCHIVE_ERRORS as e:
            incomplete.add(export_of(path))
            reported.add(path)
            _note_failure(job, path.name, f"the archive is damaged ({type(e).__name__}): download it again")
    if not info["total"] and not info["failed"]:
        raise GoogleError("There are no Google Photos pictures in these archives")
    albums: dict[str, int] = {}
    for path in files:
        try:
            for name, size, opener in _entries(path):
                job.check()
                at = _place(name)
                if not at or at[2].lower().endswith(".json"):
                    continue
                key, base = f"{export_of(path)}/{at[0]}", at[2]
                ext = Path(base).suffix.lower()
                if not ctx.classify(ext):
                    info["unsupported"][ext or "none"] = info["unsupported"].get(ext or "none", 0) + 1
                    continue
                info["current"] = base
                try:
                    if size < 0:
                        raise ValueError("a link, not a picture")
                    _import_entry(job, base, size, opener, sidecars[key].find(base), titles.get(key), albums,
                                  export_of(path) in incomplete, bool(_LOCKED_DIR.match(at[1])))
                except GoogleError:
                    raise
                except Exception as e:      # this one only; the rest goes on
                    ctx.db().rollback()
                    _note_failure(job, base, str(e) or type(e).__name__)
                info["done"] += 1
        except _ARCHIVE_ERRORS as e:
            if path not in reported:        # or it was said when it was read first
                _note_failure(job, path.name, f"reading it broke off ({e}): import again")
    info["current"] = None


def _say_if_visible(chash: str | None, why: str) -> None:
    """A photo Google holds locked or deleted may have come in earlier, when
    its JSON was missing. Only the user can say what is to become of it."""
    if ctx.db().execute("SELECT 1 FROM google_undetailed u JOIN media m ON m.content_hash = u.content_hash "
                        "WHERE u.content_hash = ? AND m.private_to IS NULL AND m.trashed_at IS NULL", (chash,)).fetchone():
        where = "Locked Folder" if why == "skipped_locked" else "bin"
        raise ValueError(f"is in Google's {where}, but came in earlier without its details: lock or delete it here")


def _import_entry(job: Job, base: str, size: int, opener, facts: dict | None, title: str | None,
                  albums: dict[str, int], incomplete: bool, locked: bool) -> None:
    info, db = job.info, ctx.db()
    if (facts or {}).get("damaged") or (facts is None and incomplete and not locked):
        raise ValueError("its details are in a part that is damaged or not complete, so it may be a locked photo: "
                         "add that part again, then import")
    keep_out = "skipped_locked" if locked or (facts or {}).get("inLockedFolder") \
        else "skipped_trashed" if (facts or {}).get("trashed") else None
    if keep_out and not db.execute("SELECT 1 FROM google_undetailed LIMIT 1").fetchone():
        info[keep_out] += 1             # never brought in where everybody can see it
        return
    if not keep_out and (facts is None or facts.get("conflict")):
        info["no_details"] += 1
        facts = None
    _need_room(size)
    tmp = _staging() / f"{uuid.uuid4().hex}{Path(base).suffix.lower()}"
    try:
        with opener() as src, tmp.open("wb") as out:
            left = size
            while buf := src.read(1 << 20):
                job.check()
                left -= len(buf)
                if left < 0:
                    raise OSError("larger than the archive says")
                out.write(buf)
            if left:
                raise OSError("cut short")
        chash = ctx.quick_hash_file(tmp)
        if keep_out:
            _say_if_visible(chash, keep_out)
            info[keep_out] += 1
            return
        known, facts = facts is not None, facts or {}
        outcome, mid = store_file(tmp, base, taken=facts.get("taken"), lat=facts.get("lat"), lng=facts.get("lng"))
    finally:
        tmp.unlink(missing_ok=True)
    info[outcome] += 1
    if outcome == "in_trash":
        return
    now = time.time()
    if outcome == "added" and facts.get("archived"):
        db.execute("UPDATE media SET archived = 1 WHERE id = ?", (mid,))
    if outcome == "added" and not known:
        db.execute("INSERT OR IGNORE INTO google_undetailed (content_hash) VALUES (?)", (chash,))
    elif known and db.execute("DELETE FROM google_undetailed WHERE content_hash = ?", (chash,)).rowcount:
        db.execute("UPDATE media SET taken_at = COALESCE(taken_at, ?), lng = CASE WHEN lat IS NULL THEN ? ELSE lng END, "
                   "lat = COALESCE(lat, ?), archived = MAX(archived, ?) WHERE id = ?",
                   (facts.get("taken"), facts.get("lng"), facts.get("lat"), int(bool(facts.get("archived"))), mid))
    public = "SELECT ?, ? FROM media WHERE id = ? AND private_to IS NULL"
    if facts.get("favorited"):
        db.execute(f"INSERT OR IGNORE INTO favorites (media_id, created_at) {public}", (mid, now, mid))
    if title and not db.execute("SELECT 1 FROM album_media am JOIN albums a ON a.id = am.album_id "
                                "WHERE a.name = ? AND am.media_id = ?", (title, mid)).fetchone():
        aid = albums.get(title)
        if aid is None:
            # Never into an album with a public link: that would publish it.
            r = db.execute("SELECT id FROM albums WHERE name = ? AND private_to IS NULL AND share_token IS NULL "
                           "ORDER BY id LIMIT 1", (title,)).fetchone()
            aid = r["id"] if r else db.execute(
                "INSERT INTO albums (name, created_at, updated_at) VALUES (?, ?, ?)", (title, now, now)).lastrowid
            albums[title] = aid
            info["albums"] = len(albums)
        db.execute("INSERT OR IGNORE INTO album_media (album_id, media_id, added_at) "
                   "SELECT ?, id, ? FROM media WHERE id = ? AND private_to IS NULL", (aid, now, mid))
        db.execute("UPDATE albums SET updated_at = ? WHERE id = ?", (now, aid))
    db.commit()


_part_lock = threading.Lock()


def add_archive_chunk(name: str, offset: int, total: int, stream) -> dict:
    """Append one piece of an archive the browser is sending. A piece at the
    wrong place answers 409 with the size that is there, to go on from."""
    if not _ARCHIVE.match(name):
        raise Refused("Only Takeout archives (.zip or .tgz) can be added")
    d = takeout_dir()
    if d.is_symlink():
        raise Refused("The Takeout folder must not be a link", 409)
    d.mkdir(exist_ok=True)
    dest, part = d / name, d / (name + ".part")
    if not _part_lock.acquire(timeout=60):
        raise Refused("Another archive is being received", 409)
    try:
        if dest.exists():
            if dest.stat().st_size == total:
                return {"size": total, "complete": True}
            raise Refused("A different archive with this name is already there", 409)
        have = part.stat().st_size if part.exists() else 0
        if offset != have:
            return {"size": have, "complete": False, "conflict": True}
        if total <= 0 or offset > total:
            raise Refused("wrong size")
        _need_room(total - have)
        with part.open("ab") as f:
            while buf := stream.read(1 << 20):
                have += len(buf)
                if have > total:
                    f.truncate(offset)
                    raise Refused("more data than announced")
                f.write(buf)
        if have == total:
            part.rename(dest)
        return {"size": have, "complete": have == total}
    finally:
        _part_lock.release()


# ---------- Connecting an account ----------

def _revoke(account: dict) -> None:
    try:
        _open("POST", REVOKE_URL, {"Content-Type": "application/x-www-form-urlencoded"},
              urllib.parse.urlencode({"token": account.get("refresh_token", "")}).encode(), timeout=15).close()
    except GoogleError:
        pass                            # already ended on Google's side, or offline


def _usable_origin(origin: str) -> bool:
    """Google sends people back only to https addresses, or to this computer."""
    try:
        u = urllib.parse.urlsplit(origin)
        host = u.hostname or ""
    except ValueError:
        return False
    if u.path or u.query or u.fragment or u.username or not host:
        return False
    if u.scheme == "http":
        return host in ("localhost", "127.0.0.1")
    return u.scheme == "https" and not re.fullmatch(r"[\d.]+|.*:.*", host)


def begin_connect(uid: int, origin: str) -> str:
    client = _client()
    if not client:
        raise Refused("An admin has to enter the Google client ID first", 409)
    if not _usable_origin(origin):
        raise Refused("Google only connects to an https address: open Chitra by its https name and try again", 409)
    now = time.time()
    with _store_lock:
        for s in [s for s, f in _flows.items() if f["expires"] < now]:
            del _flows[s]
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
        redirect_uri = origin + "/api/google/callback"
        _flows[state] = {"uid": uid, "verifier": verifier, "redirect_uri": redirect_uri, "expires": now + 900}
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": client[0], "redirect_uri": redirect_uri, "response_type": "code",
        "scope": f"{SCOPE_WHO} {SCOPE_SEND} {SCOPE_PICK}", "access_type": "offline", "prompt": "consent",
        "state": state, "code_challenge": challenge, "code_challenge_method": "S256"})


def _who(id_token) -> str | None:
    """Google's number for the account, from a token Google itself just sent
    over TLS (which is why its signature needs no check)."""
    try:
        part = str(id_token).split(".")[1]
        return str(json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))["sub"]) or None
    except (IndexError, KeyError, TypeError, ValueError):
        return None


def finish_connect(uid: int, args) -> str:
    """The word shown to the user: connected | denied | expired | failed."""
    with _store_lock:
        flow = _flows.pop(args.get("state") or "", None)
    # Only the person who started may finish: a link with somebody else's
    # code must not tie this account to a stranger's Google Photos.
    if not flow or flow["uid"] != uid or flow["expires"] < time.time():
        return "expired"
    if args.get("error") or not args.get("code"):
        return "denied"
    client = _client()
    if not client:
        return "failed"
    try:
        d = _form(TOKEN_URL, {"client_id": client[0], "client_secret": client[1], "code": args["code"],
                              "code_verifier": flow["verifier"], "grant_type": "authorization_code",
                              "redirect_uri": flow["redirect_uri"]})
    except GoogleError as e:
        print(f"[google] connecting failed: {e}")
        return "failed"
    scopes = str(d.get("scope") or "").split()
    if not d.get("refresh_token"):
        return "failed"
    if not {SCOPE_SEND, SCOPE_PICK} & set(scopes):
        _revoke(d)
        return "denied"
    who = _who(d.get("id_token"))
    if not who or _load_store()["people"].get(str(uid)) != who:
        # What was sent to another account is not in this one. Noted only
        # after clearing: if that fails, the next try clears again.
        cancel_export(uid, drop=True)
        _clear_history(uid)
        with _store_lock:
            store = _load_store()
            store["people"][str(uid)] = who
            _save_store(store)
    _set_account(uid, {"refresh_token": d["refresh_token"], "scopes": scopes, "connected_at": time.time()})
    return "connected"


# ---------- Routes ----------

def _uid() -> int:
    u = ctx.current_user()
    return u["id"] if u else 0          # 0: a server without accounts


def _is_admin() -> bool:
    u = ctx.current_user()
    return u["role"] == "admin" if u else not ctx.auth_required()


def _admin() -> None:
    if not _is_admin():
        raise Refused("Only an admin can do this", 403)


def _connected(scope: str) -> None:
    acc = _account(_uid())
    if not acc:
        raise Refused("Connect Google Photos first", 409)
    if scope not in acc.get("scopes", []):
        raise Refused("Google Photos was connected without this permission: disconnect, connect again "
                      "and leave every box ticked", 409)


def status() -> dict:
    uid, admin = _uid(), _is_admin()
    counts = {r["status"]: r["n"] for r in ctx.db().execute(
        "SELECT status, COUNT(*) AS n FROM google_exports WHERE user_id = ? GROUP BY status", (uid,))}
    failed = [dict(r) for r in ctx.db().execute(
        "SELECT m.name, e.error FROM google_exports e JOIN media m ON m.id = e.media_id AND m.private_to IS NULL "
        "WHERE e.user_id = ? AND e.status = 'failed' ORDER BY e.done_at DESC LIMIT 20", (uid,))]
    ex, pick = _exports.get(uid), _picks.get(uid)
    acc = _account(uid)
    out = {"ok": True, "configured": _client() is not None, "connected": acc is not None, "admin": admin,
           "can_send": bool(acc and SCOPE_SEND in acc.get("scopes", [])),
           "can_pick": bool(acc and SCOPE_PICK in acc.get("scopes", [])),
           "export": {"pending": counts.get("pending", 0), "done": counts.get("done", 0),
                      "failed": counts.get("failed", 0), "skipped": counts.get("skipped", 0),
                      "failures": failed, **(ex.info if ex else {"state": "idle", "error": None})},
           "pick": pick.info if pick else None}
    if admin:
        out["takeout"] = {"archives": archives(), "job": _takeout.info if _takeout else None,
                          "folder": str(takeout_dir())}
    return out


def install(app_module) -> None:
    global ctx
    ctx = app_module
    app = ctx.app

    def route(path: str, methods=("POST",)):
        def deco(fn):
            def view(**kw):
                try:
                    r = fn(**kw)
                    return jsonify(r) if isinstance(r, dict) else r
                except Refused as e:
                    return jsonify({"ok": False, "error": str(e)}), e.status
                except GoogleError as e:
                    code = 409 if e.code == "signed_out" else 502
                    return jsonify({"ok": False, "error": str(e)}), code
            app.add_url_rule("/api/google" + path, "google_" + fn.__name__, view, methods=list(methods))
            return fn
        return deco

    @route("/status", ("GET",))
    def get_status():
        return status()

    @route("/client")
    def set_client():
        _admin()
        body = ctx._json_obj()
        cid, sec = ctx._str_field(body, "client_id").strip(), ctx._str_field(body, "client_secret").strip()
        if not re.fullmatch(r"[\w.\-]+\.apps\.googleusercontent\.com", cid) or not sec or len(sec) > 200:
            raise Refused("That does not look like a Google client ID and secret")
        with _store_lock:
            d = _load_store()
            if d["client"].get("id") != cid:
                d["accounts"] = {}      # they were given to the old client
            d["client"] = {"id": cid, "secret": sec}
            _save_store(d)
            _access.clear()
        return {"ok": True}

    @route("/connect")
    def connect():
        return {"ok": True, "url": begin_connect(_uid(), ctx._str_field(ctx._json_obj(), "origin"))}

    @route("/callback", ("GET",))
    def callback():
        resp = redirect("/?google=" + finish_connect(_uid(), request.args))
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @route("/disconnect")
    def disconnect():
        uid = _uid()
        cancel_export(uid, drop=False)
        if _picks.get(uid):
            _picks[uid].cancel()
        acc = _account(uid)
        if acc:
            _set_account(uid, None)
            _revoke(acc)
        return {"ok": True}

    @route("/export")
    def export():
        body = ctx._json_obj()
        aid, ids = body.get("album_id"), body.get("ids")
        if aid is not None:
            if not isinstance(aid, int) or isinstance(aid, bool):
                raise Refused("album_id must be a number")
            if not ctx.db().execute("SELECT 1 FROM albums WHERE id = ? AND private_to IS NULL", (aid,)).fetchone():
                raise Refused("There is no such album", 404)
            ids = [r[0] for r in ctx.db().execute(
                "SELECT am.media_id FROM album_media am JOIN media m ON m.id = am.media_id "
                "WHERE am.album_id = ? AND m.trashed_at IS NULL AND m.private_to IS NULL", (aid,))]
        if not isinstance(ids, list):
            raise Refused("ids or album_id required")
        _connected(SCOPE_SEND)
        dry = body.get("dry_run") is True
        out = queue_export(_uid(), [str(i) for i in ids], aid or 0, dry)
        if not dry and out["queued"]:
            start_export(_uid())
        return {"ok": True, **out}

    @route("/export/retry")
    def export_retry():
        _connected(SCOPE_SEND)
        ctx.db().execute("UPDATE google_exports SET status = 'pending', error = NULL "
                         "WHERE user_id = ? AND status = 'failed'", (_uid(),))
        ctx.db().commit()
        start_export(_uid())
        return {"ok": True}

    @route("/export/cancel")
    def export_cancel():
        cancel_export(_uid(), drop=True)
        return {"ok": True}

    @route("/pick")
    def pick():
        _connected(SCOPE_PICK)
        return {"ok": True, "url": start_pick(_uid())}

    @route("/pick/cancel")
    def pick_cancel():
        job = _picks.get(_uid())
        if job:
            job.cancel()
        return {"ok": True}

    @route("/takeout/files/<name>")
    def takeout_file(name: str):
        _admin()
        offset, total = ctx._int_arg("offset", 0, 0), ctx._int_arg("total", 0, 0)
        r = add_archive_chunk(name, offset, total, request.stream)
        if r.pop("conflict", False):
            return jsonify({"ok": False, "error": "wrong offset", **r}), 409
        return {"ok": True, **r}

    @route("/takeout/import")
    def takeout_import():
        _admin()
        start_takeout(_uid())
        return {"ok": True}

    @route("/takeout/cancel")
    def takeout_cancel():
        _admin()
        if _takeout:
            _takeout.cancel()
        return {"ok": True}

    @route("/takeout/clear")
    def takeout_clear():
        _admin()
        if _takeout and _takeout.active:
            raise Refused("Wait until the import has finished", 409)
        n = 0
        for a in archives():
            (takeout_dir() / (a["name"] + ("" if a["complete"] else ".part"))).unlink(missing_ok=True)
            n += 1
        return {"ok": True, "deleted": n}
