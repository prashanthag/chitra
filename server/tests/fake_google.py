"""A stand-in for the Google endpoints google_photos.py talks to: OAuth,
the Library API (uploads, items, albums) and the Picker API. Real HTTP on a
local port, so headers, bodies and retries are exercised for real."""
from __future__ import annotations

import base64
import hashlib
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakeGoogle:
    def __init__(self):
        self.lock = threading.Lock()
        self.requests: list[tuple[str, str]] = []
        self.refresh_ok = True
        self.scopes: str | None = None      # None: whatever was asked for
        self.token_calls: list[dict] = []
        self.revoked: list[str] = []
        self.uploads: dict[str, bytes] = {}     # token -> bytes
        self.sessions: dict[str, dict] = {}     # resumable uploads
        self.items: list[dict] = []             # created media items
        self.albums: dict[str, dict] = {}
        self.fail: list[tuple[str, int, int]] = []  # [path part, status, times]
        self.item_status: dict[str, dict] = {}  # file name -> status instead of an item
        self.break_chunk_at: int | None = None  # lose the connection's answer once
        self.picked: list[dict] | None = None   # None: the user is still picking
        self.media: dict[str, tuple[bytes, str]] = {}
        self.deleted_sessions: list[str] = []
        self.sub = "person-1"
        self.token_status: list[tuple[int, str]] = []   # answers to give at /token first
        self.hooks: dict[str, object] = {}      # path part -> called before answering
        self.redirect: str | None = None        # where /media/ sends the caller
        self.short: set[str] = set()            # /media/ keys that end before their length
        self.cut: set[str] = set()              # /media/ keys that break off
        self.lose_final: str | None = None      # 'final' | 'active': last piece's answer is lost
        self.n = 0
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _send(self, status, body=b"", headers=None):
                if isinstance(body, (dict, list)):
                    body = json.dumps(body).encode()
                self.send_response(status)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _any(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n)
                for part, hook in list(outer.hooks.items()):
                    if part in self.path:
                        hook()
                with outer.lock:
                    outer.requests.append((self.command, self.path))
                    for f in outer.fail:
                        if f[0] in self.path and f[2] > 0:
                            f[2] -= 1
                            return self._send(f[1], {"error": {"code": f[1], "message": f"fake {f[1]}"}})
                    return outer.answer(self, body)

            do_GET = do_POST = do_DELETE = _any

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self):
        self.http.shutdown()
        self.http.server_close()

    def fail_next(self, part: str, status: int, times: int = 1):
        self.fail.append([part, status, times])

    def count(self, part: str) -> int:
        return sum(part in p for _, p in self.requests)

    def next_id(self, kind: str) -> str:
        self.n += 1
        return f"{kind}-{self.n}"

    def answer(self, h, body: bytes):
        url = urllib.parse.urlsplit(h.path)
        path, q = url.path, dict(urllib.parse.parse_qsl(url.query))
        if path == "/token":
            f = dict(urllib.parse.parse_qsl(body.decode()))
            self.token_calls.append(f)
            if self.token_status:
                st, why = self.token_status.pop(0)
                return h._send(st, {"error": why})
            if f["grant_type"] == "authorization_code":
                if f["code"] != "good-code":
                    return h._send(400, {"error": "invalid_grant"})
                return h._send(200, {"access_token": "AT", "refresh_token": "RT", "expires_in": 3600, "id_token": self.id_token(),
                                     "scope": self.scopes or " ".join(ALL_SCOPES)})
            if not self.refresh_ok:
                return h._send(400, {"error": "invalid_grant"})
            return h._send(200, {"access_token": "AT", "expires_in": 3600})
        if path == "/revoke":
            self.revoked.append(dict(urllib.parse.parse_qsl(body.decode()))["token"])
            return h._send(200, {})
        if h.headers.get("Authorization") != "Bearer AT":
            return h._send(401, {"error": {"code": 401, "message": "no token"}})
        if path == "/v1/uploads":
            if h.headers["X-Goog-Upload-Protocol"] == "raw":
                tok = self.next_id("up")
                self.uploads[tok] = body
                return h._send(200, tok.encode())
            assert h.headers["X-Goog-Upload-Command"] == "start"
            sid = self.next_id("ses")
            self.sessions[sid] = {"data": b"", "size": int(h.headers["X-Goog-Upload-Raw-Size"])}
            return h._send(200, b"", {"X-Goog-Upload-URL": f"{self.url}/session/{sid}",
                                      "X-Goog-Upload-Chunk-Granularity": "1024"})
        if path.startswith("/session/"):
            s, cmd = self.sessions[path.split("/")[-1]], h.headers["X-Goog-Upload-Command"]
            if cmd == "query" and s.get("final"):
                return h._send(200, b"", {"X-Goog-Upload-Status": "final"})
            if cmd == "query":
                return h._send(200, b"", {"X-Goog-Upload-Status": "active",
                                          "X-Goog-Upload-Size-Received": str(len(s["data"]))})
            assert int(h.headers["X-Goog-Upload-Offset"]) == len(s["data"]), "bytes out of order"
            if self.break_chunk_at is not None and len(s["data"]) >= self.break_chunk_at:
                self.break_chunk_at = None
                s["data"] += body[:1024]                # part of it arrived
                return h._send(503, b"")
            s["data"] += body
            if "finalize" not in cmd:
                assert len(body) % 1024 == 0
                return h._send(200)
            assert len(s["data"]) == s["size"]
            if self.lose_final:
                s["final"], self.lose_final = self.lose_final == "final", None
                return h._send(503)
            tok = self.next_id("up")
            self.uploads[tok] = s["data"]
            return h._send(200, tok.encode())
        if path == "/v1/albums":
            aid = self.next_id("album")
            self.albums[aid] = {"title": json.loads(body)["album"]["title"], "items": []}
            return h._send(200, {"id": aid})
        if path.endswith(":batchAddMediaItems"):
            aid = path.split("/")[-1].split(":")[0]
            ids = json.loads(body)["mediaItemIds"]
            known = {i["id"] for i in self.items}
            if aid not in self.albums or not set(ids) <= known:
                return h._send(400, {"error": {"code": 400, "message": "invalid id"}})
            self.albums[aid]["items"] += ids
            return h._send(200, {})
        if path == "/v1/mediaItems:batchCreate":
            d = json.loads(body)
            assert 1 <= len(d["newMediaItems"]) <= 50
            if d.get("albumId") and d["albumId"] not in self.albums:
                return h._send(404, {"error": {"code": 404, "message": "no album"}})
            res = []
            for i in d["newMediaItems"]:
                s = i["simpleMediaItem"]
                if s["fileName"] in self.item_status:
                    res.append({"uploadToken": s["uploadToken"], "status": self.item_status[s["fileName"]]})
                    continue
                it = {"id": self.next_id("item"), "name": s["fileName"], "bytes": self.uploads[s["uploadToken"]]}
                self.items.append(it)
                if d.get("albumId"):
                    self.albums[d["albumId"]]["items"].append(it["id"])
                res.append({"uploadToken": s["uploadToken"], "status": {"message": "Success"},
                            "mediaItem": {"id": it["id"]}})
            return h._send(200, {"newMediaItemResults": res})
        if path == "/v1/sessions":
            return h._send(200, {"id": "pick1", "pickerUri": "https://photos.google.com/picker/pick1",
                                 "pollingConfig": {"pollInterval": "0.02s", "timeoutIn": "30s"}, "mediaItemsSet": False})
        if path.startswith("/v1/sessions/"):
            if h.command == "DELETE":
                self.deleted_sessions.append(path.split("/")[-1])
                return h._send(200, {})
            return h._send(200, {"id": "pick1", "mediaItemsSet": self.picked is not None,
                                 "pollingConfig": {"pollInterval": "0.02s", "timeoutIn": "30s"}})
        if path == "/v1/mediaItems":
            assert q["sessionId"] == "pick1"
            at = int(q.get("pageToken") or 0)
            out = {"mediaItems": self.picked[at:at + 2]}      # small pages: paging is used
            if at + 2 < len(self.picked):
                out["nextPageToken"] = str(at + 2)
            return h._send(200, out)
        if path.startswith("/media/"):
            if self.redirect:
                return h._send(302, b"", {"Location": self.redirect})
            key = path[len("/media/"):]
            data, mime = self.media[key]
            if key in self.short:
                self.short.discard(key)
                h.send_response(200)
                h.send_header("Content-Type", mime)
                h.send_header("Content-Length", str(len(data)))
                h.end_headers()
                h.wfile.write(data[:-20])
                h.close_connection = True
                return None
            if key in self.cut:
                self.cut.discard(key)
                h.send_response(200)
                h.send_header("Content-Type", mime)
                h.send_header("Transfer-Encoding", "chunked")
                h.end_headers()
                h.wfile.write(b"10\r\nabc")
                h.close_connection = True
                return None
            return h._send(200, data, {"Content-Type": mime})
        return h._send(404, {"error": {"code": 404, "message": path}})

    def id_token(self) -> str:
        body = base64.urlsafe_b64encode(json.dumps({"sub": self.sub}).encode()).rstrip(b"=").decode()
        return f"e30.{body}.sig"

    def pickable(self, name: str, data: bytes, mime: str, *, video=False, created="2021-05-06T07:08:09Z", **meta) -> dict:
        key = hashlib.sha1(name.encode()).hexdigest()[:10]
        self.media[key + ("=dv" if video else "=d")] = (data, mime)
        return {"id": "g" + key, "type": "VIDEO" if video else "PHOTO", "createTime": created,
                "mediaFile": {"baseUrl": f"{self.url}/media/{key}", "mimeType": mime, "filename": name,
                              "mediaFileMetadata": meta}}


ALL_SCOPES = ("openid", "https://www.googleapis.com/auth/photoslibrary.appendonly",
              "https://www.googleapis.com/auth/photospicker.mediaitems.readonly")
