#!/usr/bin/env python3
"""End-to-end test: real APK on the Android emulator against a throwaway
chitra server. Proves the phone-side backup the way a user would see it.

What it checks
  1. Folder-selective backup: only the Camera folder is uploaded, Screenshots
     stays on the phone until it is switched on, then backfills.
  2. Nothing is sent twice: a second run uploads 0 files (ledger), and after a
     simulated reinstall (ledger wiped) the server's /api/upload/check stops
     every re-send before a byte moves.
  3. The uploads show up in the app's "Uploads" filter (screenshot) and in the
     server's Recently-uploaded feed, newest first.
  4. Latency thresholds hold on the test server (tests/bench_latency.py).

Run (from android/):  ../server/.venv/bin/python e2e/e2e.py   # needs Pillow; boots emulator photos_test
Env: AVD=<name> PORT=8765 KEEP=1 (leave emulator+server running for a look)
"""
import http.server as http_server
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
ANDROID = HERE.parent
SERVER = ANDROID.parent / "server"
SDK = Path(os.environ.get("ANDROID_SDK_ROOT", Path.home() / "Android" / "Sdk"))
ADB = str(SDK / "platform-tools" / "adb")
EMU = str(SDK / "emulator" / "emulator")
AVD = os.environ.get("AVD", "photos_test")
PORT = int(os.environ.get("PORT", "8765"))
PKG = "com.buildapp.photos"
OUT = HERE / "out"
OUT.mkdir(exist_ok=True)
APK = ANDROID / "app/build/outputs/apk/debug/app-debug.apk"
PY = str(SERVER / ".venv/bin/python")

CAMERA = ["e2e_cam_1.jpg", "e2e_cam_2.jpg", "e2e_cam_3.jpg"]
SHOTS = ["e2e_shot_1.jpg", "e2e_shot_2.jpg"]
VIDEO = "e2e_cam_clip.mp4"

results = []


def step(name, ok, detail=""):
    results.append({"step": name, "ok": bool(ok), "detail": detail})
    print(f"[{'PASS' if ok else 'FAIL'}] {name}{(' - ' + detail) if detail else ''}", flush=True)
    if not ok and not os.environ.get("CONTINUE"):
        raise SystemExit(f"step failed: {name}")


def sh(*cmd, check=True, timeout=120):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if check and r.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)}\n{r.stdout}\n{r.stderr}")
    return r.stdout


def adb(*args, **kw):
    return sh(ADB, *args, **kw)


SESSION = {"token": None}   # set once accounts exist (see the last E2E section)


def http(path, method="GET", data=None):
    headers = {"Content-Type": "application/json"} if data else {}
    if SESSION["token"]:
        headers["Authorization"] = f"Bearer {SESSION['token']}"
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", method=method, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def wait_for(pred, timeout, every=1.0, what="condition"):
    t0 = time.time()
    while time.time() - t0 < timeout:
        v = pred()
        if v:
            return v
        time.sleep(every)
    raise TimeoutError(what)


# ---------------------------------------------------------------- fixtures
def make_fixtures(d: Path):
    """Photo-sized fixtures. The backup planner ignores files under 10 KB
    (launcher icons and other system images also live in MediaStore), so a
    flat-colour JPEG (~5 KB) would never be picked up; noise makes them
    compress like real photos (~300 KB)."""
    import random
    from PIL import Image
    rnd = random.Random(42)
    for i, name in enumerate(CAMERA + SHOTS):
        im = Image.new("RGB", (1024, 768), (40 * i + 20, 90, 160 - 20 * i))
        px = im.load()
        for y in range(0, 768, 2):
            for x in range(0, 1024, 2):
                v = rnd.randrange(0, 90)
                px[x, y] = (v + 40 * i, v + 60, 200 - v)
        exif = Image.Exif()
        stamp = f"2024:05:{10 + i:02d} 10:00:00"
        exif[0x0132] = stamp                     # IFD0 DateTime
        exif.get_ifd(0x8769)[0x9003] = stamp     # Exif DateTimeOriginal (what the server reads)
        im.save(d / name, "JPEG", quality=85, exif=exif.tobytes())
    if shutil.which("ffmpeg"):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc=duration=3:size=640x480:rate=15", "-pix_fmt", "yuv420p",
                        str(d / VIDEO)], check=True)


def noise_jpeg(path: Path, i: int, gps_fix=None):
    """Photo-sized noise JPEG (the planner ignores files under 10 KB)."""
    import random
    from PIL import Image
    rnd = random.Random(i)
    im = Image.new("RGB", (1024, 768), (40 * i % 255, 90, 160))
    px = im.load()
    for y in range(0, 768, 2):
        for x in range(0, 1024, 2):
            v = rnd.randrange(0, 90)
            px[x, y] = (v + 20, v + 60, 200 - v)
    exif = None
    if gps_fix:
        sys.path.insert(0, str(SERVER / "tests"))
        import support
        exif = support.exif_bytes(taken="2024:05:20 10:00:00", gps=gps_fix)
    im.save(path, "JPEG", quality=85, **({"exif": exif} if exif else {}))


def media_scan(device_path: str):
    r = adb("shell", "content", "call", "--uri", "content://media", "--method", "scan_file",
            "--arg", device_path, check=False)
    if "Result" not in r:
        adb("shell", "am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
            "-d", f"file://{device_path}", check=False)
    time.sleep(2)


# ---------------------------------------------------------------- server
def start_server(tmp: Path):
    media = tmp / "media"
    (media / "Seed").mkdir(parents=True)
    from PIL import Image
    Image.new("RGB", (64, 64), (10, 10, 10)).save(media / "Seed" / "seed.jpg", "JPEG")
    env = dict(os.environ, PHOTO_ROOT=str(media), CACHE_DIR=str(tmp / "cache"), PORT=str(PORT),
               HOST="0.0.0.0", CHITRA_READONLY="0", CLIP_WARM="0", LOG_REQUESTS="1", THUMB_WARM="0")
    log = open(OUT / "server.log", "w")
    p = subprocess.Popen([PY, "app.py"], cwd=SERVER, env=env, stdout=log, stderr=subprocess.STDOUT)
    wait_for(lambda: _healthy(), 30, what="server health")
    return p


def _healthy():
    try:
        return http("/api/health")["ok"]
    except Exception:
        return False


def server_log_count(pattern):
    return len(re.findall(pattern, (OUT / "server.log").read_text()))


# ---------------------------------------------------------------- emulator
def start_emulator():
    devs = adb("devices").strip().splitlines()[1:]
    if any(d.startswith("emulator-") and "device" in d for d in devs):
        print("emulator already running")
        return None
    log = open(OUT / "emulator.log", "w")
    p = subprocess.Popen([EMU, "-avd", AVD, "-no-window", "-no-audio", "-no-boot-anim",
                          "-gpu", "swiftshader_indirect", "-no-snapshot", "-wipe-data"],
                         stdout=log, stderr=subprocess.STDOUT)
    adb("wait-for-device", timeout=300)
    wait_for(lambda: adb("shell", "getprop", "sys.boot_completed", check=False).strip() == "1",
             300, every=3, what="boot_completed")
    time.sleep(5)
    adb("shell", "input", "keyevent", "82")           # unlock
    adb("shell", "settings", "put", "global", "window_animation_scale", "0")
    adb("shell", "settings", "put", "global", "transition_animation_scale", "0")
    adb("shell", "settings", "put", "global", "animator_duration_scale", "0")
    return p


def push_media(fixtures: Path):
    adb("shell", "mkdir", "-p", "/sdcard/DCIM/Camera", "/sdcard/Pictures/Screenshots")
    for n in CAMERA:
        adb("push", str(fixtures / n), f"/sdcard/DCIM/Camera/{n}")
    if (fixtures / VIDEO).exists():
        adb("push", str(fixtures / VIDEO), f"/sdcard/DCIM/Camera/{VIDEO}")
    for n in SHOTS:
        adb("push", str(fixtures / n), f"/sdcard/Pictures/Screenshots/{n}")
    scan_paths = [f"/storage/emulated/0/DCIM/Camera/{n}" for n in CAMERA + ([VIDEO] if (fixtures / VIDEO).exists() else [])]
    scan_paths += [f"/storage/emulated/0/Pictures/Screenshots/{n}" for n in SHOTS]
    for pth in scan_paths:
        # MediaStore.scanFile() as the shell user; fall back to the legacy broadcast.
        r = adb("shell", "content", "call", "--uri", "content://media", "--method", "scan_file",
                "--arg", pth, check=False)
        if "Result" not in r:
            adb("shell", "am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
                "-d", f"file://{pth}", check=False)

    def indexed():
        rows = adb("shell", "content", "query", "--uri", "content://media/external/file",
                   "--projection", "_display_name", check=False)
        return all(n in rows for n in CAMERA + SHOTS)
    wait_for(indexed, 60, every=2, what="MediaStore indexing")


def launch(fresh=False, **extras):
    # --activity-single-top: a relaunch while the activity is already on top
    # must reach onNewIntent. Without the flag Android just brings the task to
    # the front and drops the intent (no onCreate, no onNewIntent), so every
    # launch after the first silently changed nothing. fresh=True force-stops
    # the app first so the UI starts on the gallery regardless of where the
    # previous step left it.
    args = [ADB, "shell", "am", "start"] + (["-S"] if fresh else []) + \
        ["-W", "--activity-single-top", "-n", f"{PKG}/.MainActivity"]
    for k, v in extras.items():
        if isinstance(v, bool):
            args += ["--ez", k, "true" if v else "false"]
        else:
            args += ["--es", k, str(v)]
    sh(*args)


def uploads():
    return http("/api/media?album=uploads&sort=added&per_page=100")["items"]


def screenshot(name):
    data = subprocess.run([ADB, "exec-out", "screencap", "-p"], capture_output=True, timeout=60).stdout
    (OUT / name).write_bytes(data)
    return len(data)


def ui_dump():
    adb("shell", "uiautomator", "dump", "/sdcard/ui.xml", check=False)
    return ET.fromstring(adb("shell", "cat", "/sdcard/ui.xml", check=False))


def ui_texts():
    return [n.get("text") for n in ui_dump().iter("node") if n.get("text")]


def _tap_node(node):
    x1, y1, x2, y2 = map(int, re.findall(r"\d+", node.get("bounds")))
    adb("shell", "input", "tap", str((x1 + x2) // 2), str((y1 + y2) // 2))


def tap_content_desc(desc):
    """Find a node by content-desc via uiautomator and tap its centre."""
    for node in ui_dump().iter("node"):
        if node.get("content-desc") == desc:
            _tap_node(node)
            return True
    return False


def tap_text(text):
    for node in ui_dump().iter("node"):
        if node.get("text") == text:
            _tap_node(node)
            return True
    return False


# ---------------------------------------------------------------- main
def main():
    if not APK.exists():
        sys.exit(f"build first: ./gradlew assembleDebug -Pe2eHooks=true ({APK} missing)")
    tmp = Path(tempfile.mkdtemp(prefix="chitra-e2e-"))
    fixtures = tmp / "fixtures"
    fixtures.mkdir()
    make_fixtures(fixtures)
    have_video = (fixtures / VIDEO).exists()
    server = emu = None
    try:
        server = start_server(tmp)
        print(f"[info] server up on port {PORT}", flush=True)
        emu = start_emulator()
        print("[info] emulator booted, sdk " + adb("shell", "getprop", "ro.build.version.sdk").strip(), flush=True)

        adb("install", "-r", "-g", str(APK), timeout=300)
        for perm in ("android.permission.READ_MEDIA_IMAGES", "android.permission.READ_MEDIA_VIDEO",
                     "android.permission.READ_EXTERNAL_STORAGE"):
            adb("shell", "pm", "grant", PKG, perm, check=False)
        print("[info] apk installed", flush=True)

        push_media(fixtures)
        print(f"[info] fixtures in MediaStore: {len(CAMERA)} camera + {len(SHOTS)} screenshots" + (" + 1 video" if have_video else ""), flush=True)

        base = f"http://10.0.2.2:{PORT}"
        # 1) Camera folder only
        launch(server_url=base, backup_enable=True, backup_buckets="Camera", backup_videos=True,
               backup_wifi_only=False, backup_now=True, filter="uploads")
        want = set(CAMERA) | ({VIDEO} if have_video else set())
        got = wait_for(lambda: (set(i["name"] for i in uploads()) >= want) and uploads(), 120, every=2,
                       what="camera uploads to arrive")
        names = set(i["name"] for i in got)
        # REQ-AND-031 REQ-UPLOAD-006
        step("camera folder uploaded", names == want, f"{sorted(names)}")
        # REQ-AND-031
        step("screenshots folder NOT uploaded", not (names & set(SHOTS)))
        items = uploads()
        # REQ-FEED-006 REQ-UPLOAD-006
        step("recently-uploaded is newest-first", all(
            (items[i]["added_at"] or 0) >= (items[i + 1]["added_at"] or 0) for i in range(len(items) - 1)))
        # REQ-META-001
        step("uploads carry capture date from EXIF", all(i["taken_at"] for i in items if i["kind"] == "photo"),
             "taken_at set on every photo")
        time.sleep(4)
        screenshot("app-uploads.png")
        # REQ-AND-001
        step("screenshot of Uploads filter", (OUT / "app-uploads.png").stat().st_size > 10_000)

        # 2) Second run: nothing re-sent
        posts_before = server_log_count(r"POST /api/upload ")
        launch(backup_now=True)
        time.sleep(12)
        # REQ-AND-032
        step("second run re-sends nothing", server_log_count(r"POST /api/upload ") == posts_before
             and len(uploads()) == len(want), f"{len(uploads())} on server, upload POSTs unchanged")

        # 3) Enable Screenshots -> backfills only that folder
        launch(backup_buckets="Camera,Screenshots", backup_now=True)
        got = wait_for(lambda: len(uploads()) >= len(want) + len(SHOTS) and uploads(), 90, every=2,
                       what="screenshot backfill")
        names = set(i["name"] for i in got)
        # REQ-AND-031
        step("newly enabled folder backfilled", names == want | set(SHOTS), f"{len(names)} items")
        # The app tags each upload with its phone folder and device name.
        shots = http("/api/media?album=uploads&folder=Screenshots&per_page=100")["items"]
        folders = {a.get("folder"): a for a in http("/api/albums") if a.get("folder")}
        detail = http(f"/api/media/{shots[0]['id']}") if shots else {}
        # REQ-UPLOAD-005 REQ-AND-038
        step("uploads carry phone folder and device",
             {i["name"] for i in shots} == set(SHOTS) and {"Camera", "Screenshots"} <= set(folders)
             and bool(detail.get("source_device")),
             f"folders {sorted(folders)}, device {detail.get('source_device')!r}")
        # ...and are filed under the phone's name, not left in uploads/.
        # REQ-UPLOAD-005
        step("uploads filed under the phone, not in uploads/",
             detail.get("album") not in (None, "uploads") and "/uploads/" not in detail.get("path", ""),
             f"album {detail.get('album')!r}")

        # 4) Simulated reinstall: ledger wiped, server de-dup must stop re-sends
        posts_before = server_log_count(r"POST /api/upload ")
        checks_before = server_log_count(r"POST /api/upload/check")
        launch(ledger_clear=True, backup_now=True)
        wait_for(lambda: server_log_count(r"POST /api/upload/check") > checks_before, 60, every=2,
                 what="upload/check after ledger wipe")
        time.sleep(8)
        n_after = len(uploads())
        # REQ-AND-032 REQ-HASH-003
        step("after ledger wipe, server check prevents re-upload",
             server_log_count(r"POST /api/upload ") == posts_before and n_after == len(want) + len(SHOTS),
             f"{n_after} items, no new upload POSTs, {server_log_count(r'POST /api/upload/check') - checks_before} check call(s)")
        # A re-sent file would land beside the original as <stem>_1.<ext>;
        # compare whole names, since the fixtures themselves end in _1/_2.
        # Uploads are filed into "<camera or phone>/<YYYY>/<MM-Mon>/", so
        # look at the whole media root (minus the seed folder).
        on_disk = {p.name for p in (tmp / "media").rglob("*") if p.is_file() and "Seed" not in p.parts}
        extra = sorted(on_disk - want - set(SHOTS))
        # REQ-UPLOAD-004
        step("no duplicate files on disk", not extra, f"{len(on_disk)} files" + (f", extra: {extra}" if extra else ""))

        # 4b) A renamed copy of a photo already on the server must be skipped
        #     by content hash: no upload POST, server count unchanged, but the
        #     phone records it as done (ledgered as a duplicate).
        copy_name = "e2e_cam_copy.jpg"
        adb("push", str(fixtures / CAMERA[0]), f"/sdcard/DCIM/Camera/{copy_name}")
        adb("shell", "content", "call", "--uri", "content://media", "--method", "scan_file",
            "--arg", f"/storage/emulated/0/DCIM/Camera/{copy_name}", check=False)
        wait_for(lambda: copy_name in adb("shell", "content", "query", "--uri", "content://media/external/file",
                                          "--projection", "_display_name", "--where",
                                          f"\"_display_name='{copy_name}'\"", check=False), 30, every=2,
                 what="renamed copy in MediaStore")
        posts_before = server_log_count(r"POST /api/upload ")
        checks_before = server_log_count(r"POST /api/upload/check")
        n_before = len(uploads())
        launch(backup_now=True)
        wait_for(lambda: server_log_count(r"POST /api/upload/check") > checks_before, 60, every=2,
                 what="upload/check for the renamed copy")
        time.sleep(6)
        # REQ-AND-033 REQ-HASH-002
        step("renamed copy skipped by content hash",
             server_log_count(r"POST /api/upload ") == posts_before and len(uploads()) == n_before,
             f"{len(uploads())} on server, upload POSTs unchanged")

        # 5) Settings screen renders (best effort UI navigation)
        launch(fresh=True, filter="all")   # cold start: the home screen, where the Settings icon lives
        time.sleep(4)
        # REQ-AND-030 REQ-AND-031: Settings opens from the home screen.
        # (This step used to pass when the button was missing; it cannot now.)
        if tap_content_desc("Settings"):
            time.sleep(4)
            screenshot("app-settings.png")
            step("settings screen opens", (OUT / "app-settings.png").stat().st_size > 10_000 and "Server" in " ".join(ui_texts()))
        else:
            step("settings screen opens", False, "Settings button not found via uiautomator")

        # 6) Manual albums: create one from two uploads through the API, then
        #    check the app lists it under "My albums" and opens it.
        cam_ids = [i["id"] for i in uploads() if i["name"] in CAMERA][:2]
        alb = http("/api/user_albums", "POST",
                   json.dumps({"name": "E2E album", "media_ids": cam_ids}).encode())["album"]
        # REQ-UALB-001
        step("album created via API", alb["count"] == 2 and alb["cover"] in cam_ids, f"id {alb['id']}")
        launch(fresh=True, filter="all")
        time.sleep(4)
        # Albums live under the Collections tab (bottom navigation), behind
        # the "Albums / See all" header.
        # Bottom-navigation items expose their label as text (Compose merges
        # the icon's description away); the Albums header carries a description.
        if tap_text("Collections") and (time.sleep(3) or True) and tap_content_desc("Albums"):
            time.sleep(4)
            texts = ui_texts()
            step("albums screen lists the album", "My albums" in texts and "E2E album" in texts,
                 f"texts: {[t for t in texts if 'album' in t.lower()]}")
            screenshot("app-albums.png")
            if tap_text("E2E album"):
                time.sleep(4)
                texts = ui_texts()
                step("album opens with its two items", any(t.startswith("E2E album · 2") for t in texts),
                     f"title: {[t for t in texts if t.startswith('E2E album')]}")
                screenshot("app-album.png")
            else:
                step("album opens with its two items", False, "album tile not found via uiautomator")
        else:
            step("albums screen lists the album", False, "Collections tab / Albums header not found via uiautomator")
        # The public link exposes exactly the members and nothing else.
        tok = http(f"/api/user_albums/{alb['id']}/share", "POST")["token"]
        other = [i["id"] for i in uploads() if i["id"] not in cam_ids][0]
        page = urllib.request.urlopen(f"http://127.0.0.1:{PORT}/s/a/{tok}", timeout=30).read().decode()
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/s/a/{tok}/file/{other}", timeout=30)
            leaked = True
        except urllib.error.HTTPError as e:
            leaked = e.code != 404
        # REQ-SHARE-003
        step("album share link scoped to members", all(i in page for i in cam_ids) and not leaked)

        # 7) Latency thresholds on the test server
        r = subprocess.run([PY, str(SERVER / "tests/bench_latency.py"), f"http://127.0.0.1:{PORT}",
                            "--strict", "--json", str(OUT / "bench.json")], capture_output=True, text=True)
        (OUT / "bench.txt").write_text(r.stdout + r.stderr)
        # REQ-PERF-001
        step("latency thresholds", r.returncode == 0, r.stdout.strip().splitlines()[-1] if r.stdout else r.stderr[-200:])

        # 7b) Phone edge cases found by the QA pass (docs/testing/bugs.md).
        sys.path.insert(0, str(SERVER / "tests"))
        import support  # noqa: E402  (the server suite's media factories)

        # REQ-AND-034: a photo's GPS survives the backup.
        gps = tmp / "fixtures" / "e2e_gps.jpg"
        noise_jpeg(gps, 7, gps_fix=(12.9716, 77.5946))
        adb("push", str(gps), "/sdcard/DCIM/Camera/e2e_gps.jpg")
        media_scan("/storage/emulated/0/DCIM/Camera/e2e_gps.jpg")
        launch(backup_now=True)
        got = wait_for(lambda: [i for i in uploads() if i["name"] == "e2e_gps.jpg"], 120, every=3, what="gps upload")
        row = http(f"/api/media/{got[0]['id']}")
        step("backed-up photo keeps its location", row.get("lat") is not None and abs(row["lat"] - 12.9716) < 0.01,
             f"lat={row.get('lat')} lng={row.get('lng')}")

        # REQ-AND-035: a file the server refuses is not re-sent on every run.
        dng = tmp / "fixtures" / "e2e_raw.dng"
        dng.write_bytes(b"II*\x00" + os.urandom(40_000))
        adb("push", str(dng), "/sdcard/DCIM/Camera/e2e_raw.dng")
        media_scan("/storage/emulated/0/DCIM/Camera/e2e_raw.dng")
        before = server_log_count(r"POST /api/upload ")
        launch(backup_now=True)
        time.sleep(15)
        first_run = server_log_count(r"POST /api/upload ") - before
        before = server_log_count(r"POST /api/upload ")
        launch(backup_now=True)
        time.sleep(15)
        second_run = server_log_count(r"POST /api/upload ") - before
        step("refused file is not re-sent every run", second_run == 0,
             f"upload POSTs: first run {first_run}, second run {second_run}")

        # REQ-AND-010: the editor shows the photo being edited.
        launch(fresh=True, filter="uploads")
        time.sleep(4)
        opened = tap_content_desc(CAMERA[1])
        time.sleep(2)
        edited = opened and tap_content_desc("Edit")
        time.sleep(4)
        bad = server_log_count(r"GET /api/media/[0-9a-f]{16}/full&v=[\w-]+ 404")
        good = server_log_count(r"GET /api/media/[0-9a-f]{16}/full\?v=[\w-]+ 200")
        screenshot("app-editor.png")
        step("editor loads the photo it edits", edited and bad == 0 and good >= 1,
             f"opened={opened} edit tapped={edited} preview 404s={bad} 200s={good}")
        adb("shell", "input", "keyevent", "KEYCODE_BACK")

        # REQ-AND-030: an address typed without http:// never crashes the app.
        adb("logcat", "-c", check=False)
        launch(fresh=True, server_url=f"10.0.2.2:{PORT}")
        time.sleep(6)
        alive = bool(adb("shell", "pidof", PKG, check=False).strip())
        crashed = "FATAL EXCEPTION" in adb("logcat", "-d", "-s", "AndroidRuntime:E", check=False)
        step("address without http:// does not crash the app", alive and not crashed,
             f"alive={alive} crashed={crashed}")
        launch(fresh=True, server_url=f"http://10.0.2.2:{PORT}")
        time.sleep(3)

        # 8) Accounts + Locked folder. Last, because from here on the server
        #    needs a login. Create the admin, sign the app in through a debug
        #    extra, lock one photo via the API and check the app no longer
        #    lists it.
        http("/api/users", "POST", json.dumps({"name": "e2e", "password": "e2epass"}).encode())
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/media", timeout=30)
            open_after = True
        except urllib.error.HTTPError as e:
            open_after = e.code != 401
        # REQ-AUTH-002
        step("server requires sign-in once an account exists", not open_after)
        SESSION["token"] = http("/api/login", "POST", json.dumps({"name": "e2e", "password": "e2epass"}).encode())["token"]
        target = [i for i in uploads() if i["name"] == CAMERA[0]][0]
        http("/api/media/lock", "POST", json.dumps({"ids": [target["id"]]}).encode())
        # REQ-LOCK-002
        step("locked photo leaves the uploads feed", CAMERA[0] not in {i["name"] for i in uploads()})
        launch(fresh=True, login_name="e2e", login_password="e2epass", filter="uploads")
        time.sleep(6)
        descs = [n.get("content-desc") for n in ui_dump().iter("node") if n.get("content-desc")]
        texts = ui_texts()
        # REQ-AND-020 REQ-LOCK-002
        step("app signed in and hides the locked photo",
             "Sign in" not in texts and CAMERA[1] in descs and CAMERA[0] not in descs,
             f"tiles {sorted(d for d in descs if d.startswith('e2e_'))}")
        screenshot("app-locked.png")

        # 9) Found by exploratory testing (Phase 6). Rotation first: it keeps
        # the screen, and the Locked folder never lands on the Photos tab.
        def rotate(quarter):
            adb("shell", "settings", "put", "system", "accelerometer_rotation", "0")
            adb("shell", "settings", "put", "system", "user_rotation", str(quarter))
            time.sleep(4)

        def descs():
            return [n.get("content-desc") for n in ui_dump().iter("node") if n.get("content-desc")]

        def tap_field():
            for node in ui_dump().iter("node"):
                if node.get("class") == "android.widget.EditText":
                    _tap_node(node)
                    return True
            return False

        launch(fresh=True, login_name="e2e", login_password="e2epass")
        time.sleep(5)
        tap_text("Collections")
        time.sleep(2)
        rotate(1)
        landscape = ui_texts()
        rotate(0)
        # REQ-AND-012
        step("rotation keeps the current screen", "See all" in landscape and "Albums" in landscape,
             f"texts after rotating {landscape[:6]}")
        for _ in range(4):                       # the Locked folder row sits below Trash
            if "Locked folder" in ui_texts():
                break
            adb("shell", "input", "swipe", "540", "1800", "540", "600", "300")
            time.sleep(1)
        tap_text("Locked folder")
        time.sleep(2)
        tap_field()
        adb("shell", "input", "text", "e2epass")
        tap_text("Unlock")
        time.sleep(4)
        in_locked = CAMERA[0] in descs()
        rotate(1)
        still_locked_view = "Locked folder" in ui_texts()
        rotate(0)
        adb("shell", "input", "keyevent", "KEYCODE_BACK")
        time.sleep(2)
        tap_text("Photos")
        time.sleep(3)
        on_photos = CAMERA[0] in descs()
        # REQ-AND-012 REQ-LOCK-002
        step("rotation never shows locked photos on Photos", in_locked and still_locked_view and not on_photos,
             f"locked view shown={in_locked} kept after rotating={still_locked_view} locked photo on Photos={on_photos}")

        # Places with photos at the poles (a suspected crash, verified absent).
        for i, fix in enumerate([(89.5, 10.0), (-89.9, -170.0)]):
            (tmp / "media" / "Poles").mkdir(parents=True, exist_ok=True)
            noise_jpeg(tmp / "media" / "Poles" / f"pole{i}.jpg", 40 + i, gps_fix=fix)
        http("/api/rescan", "POST")
        wait_for(lambda: not http("/api/health")["scan"]["running"], 60, what="rescan")
        adb("logcat", "-c", "-b", "crash", check=False)
        launch(fresh=True)
        time.sleep(4)
        tap_text("Collections")
        time.sleep(2)
        tap_text("Places")
        time.sleep(6)
        alive = bool(adb("shell", "pidof", PKG, check=False).strip())
        crash = [l for l in adb("logcat", "-d", "-b", "crash", check=False).splitlines() if "FATAL" in l]
        # REQ-AND-011
        step("the map survives photos at the poles", alive and not crash and any("geotagged" in x for x in ui_texts()),
             f"alive={alive} crash={crash[:2]}")

        # The viewer on a phone, as an admin (BUG-061, BUG-062), and the
        # landscape layout (REQ-AND-043).
        def bounds_of(names):
            out = {}
            for n in ui_dump().iter("node"):
                d = n.get("content-desc") or n.get("text")    # Compose shows tab labels as text
                if d in names and n.get("bounds"):
                    out[d] = tuple(map(int, re.findall(r"\d+", n.get("bounds"))))
            return out

        def screen():
            w, h = map(int, re.search(r"(\d+)x(\d+)", adb("shell", "wm", "size")).groups())
            upright = adb("shell", "settings", "get", "system", "user_rotation").strip() in ("0", "2")
            return (w, h) if upright else (h, w)

        def photo_nodes():
            return [tuple(map(int, re.findall(r"\d+", n.get("bounds")))) for n in ui_dump().iter("node")
                    if (n.get("content-desc") or "").lower().endswith(".jpg") and n.get("bounds")]

        actions = {"Close", "Info", "Share", "Favorite", "Edit", "Rotate", "Archive", "Trash"}

        def off_screen(w, h):
            got = bounds_of(actions)
            return sorted(a for a in actions if a not in got or got[a][0] < 0 or got[a][2] > w or got[a][3] > h)

        launch(fresh=True)
        time.sleep(5)
        tiles = [n for n in ui_dump().iter("node") if (n.get("content-desc") or "").lower().endswith(".jpg")]
        if tiles:
            _tap_node(tiles[0])
        time.sleep(3)
        w, h = screen()
        missing = off_screen(w, h)
        # REQ-AND-006 REQ-AND-043
        step("every viewer action is on screen in portrait", tiles and not missing,
             f"{len(tiles)} tiles; missing or off-screen: {missing}")
        rotate(1)
        w, h = screen()
        # The viewer's page is the largest photo node (the grid lies underneath).
        pages = sorted(photo_nodes(), key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), reverse=True)
        missing = off_screen(w, h)
        spans = bool(pages) and pages[0][0] <= 0 and pages[0][2] >= w
        # REQ-AND-012 REQ-AND-043
        step("the viewer fills the screen after rotating", spans and not missing,
             f"photo {pages[:1]} on a {w}x{h} screen; missing or off-screen: {missing}")
        adb("shell", "input", "keyevent", "KEYCODE_BACK")
        time.sleep(2)
        # "Photos" is also the screen's title, so the other two tabs tell.
        rail = bounds_of({"Search", "Collections"})
        rotate(0)
        w2, h2 = screen()
        bar = bounds_of({"Search", "Collections"})
        # REQ-AND-043
        step("landscape puts the tabs in a rail beside the photos",
             len(rail) == 2 and all(b[2] < w * 0.25 for b in rail.values())
             and len(bar) == 2 and all(b[1] > h2 * 0.75 for b in bar.values()),
             f"landscape tabs {rail}; portrait tabs {bar}")

        # A session ended elsewhere: Collections asks to sign in instead of
        # showing an empty library.
        launch(fresh=True)
        time.sleep(4)
        http("/api/users/me/password", "POST", json.dumps({"old": "e2epass", "new": "e2epass2"}).encode())
        tap_text("Collections")
        time.sleep(4)
        expired = ui_texts()
        http("/api/users/me/password", "POST", json.dumps({"old": "e2epass2", "new": "e2epass"}).encode())
        # REQ-AND-021
        step("an expired session on Collections asks to sign in", "Sign in" in expired, f"texts {expired[:8]}")

        # A new server address never receives the old server's token.
        seen = []

        class Recorder(http_server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.headers.get("Authorization"))
                body = b'{"ok":true,"items":[],"total":0,"page":1,"per_page":80}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_POST = do_GET

            def log_message(self, *a):
                pass

        other = http_server.ThreadingHTTPServer(("0.0.0.0", PORT + 1), Recorder)
        threading.Thread(target=other.serve_forever, daemon=True).start()
        try:
            launch(fresh=True, login_name="e2e", login_password="e2epass")
            time.sleep(5)
            tap_content_desc("Settings")
            time.sleep(2)
            tap_field()
            adb("shell", "input", "keyevent", "KEYCODE_MOVE_END")
            adb("shell", "input", "keyevent", *(["KEYCODE_DEL"] * 40))
            adb("shell", "input", "text", f"http://10.0.2.2:{PORT + 1}")
            tap_text("Save")
            time.sleep(3)
            adb("shell", "input", "keyevent", "KEYCODE_BACK")
            time.sleep(5)
        finally:
            other.shutdown()
        leaked = [a for a in seen if a]
        # REQ-AND-025
        step("a new server address never receives the old token", seen and not leaked,
             f"{len(seen)} requests, {len(leaked)} with a token")

    finally:
        (OUT / "report.json").write_text(json.dumps(results, indent=2))
        # Always keep the device log: WorkManager and app traces explain a
        # failed step far better than a timeout message.
        try:
            log = subprocess.run([ADB, "logcat", "-d", "-v", "time"], capture_output=True, text=True, timeout=60).stdout
            keep = [l for l in log.splitlines() if re.search(r"WM-|AndroidRuntime|buildapp|chitra|Backup|Upload|OkHttp", l)]
            (OUT / "logcat.txt").write_text("\n".join(keep))
            (OUT / "logcat-full.txt").write_text(log)
        except Exception as e:  # noqa: BLE001
            (OUT / "logcat.txt").write_text(f"logcat failed: {e}")
        if not os.environ.get("KEEP"):
            if emu is not None:
                adb("emu", "kill", check=False)
            if server is not None:
                server.send_signal(signal.SIGTERM)
                try:
                    server.wait(10)
                except subprocess.TimeoutExpired:
                    server.kill()
            shutil.rmtree(tmp, ignore_errors=True)
    failed = [r for r in results if not r["ok"]]
    print(f"\n{len(results) - len(failed)}/{len(results)} steps passed; artifacts in {OUT}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
