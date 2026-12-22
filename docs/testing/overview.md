# Testing overview

This is Phase 0 of the QA effort: what is in the repository, how each part is
built, run and tested, and which test tools cover which part (and why).

## What is in the repo

| Part | Type | Language / framework | Entry points |
| --- | --- | --- | --- |
| `server/app.py` | HTTP API + web host (3.5k lines, 76 routes) | Python 3.13, Flask 3.0, Pillow, SQLite, ffmpeg | `python app.py` (waitress on `HOST:PORT`, default `0.0.0.0:8000`) |
| `server/static/index.html` | Web app (single page, vanilla JS, no build step) | HTML/CSS/JS | served at `/` by the server |
| `server/gpu.py` | Library: GPU/encoder detection and ffmpeg argument builders | Python | imported by `app.py` and the face indexer |
| `server/face_indexer.py`, `recluster.py` | CLI data pipeline: face detection (InsightFace) and two-stage clustering | Python, onnxruntime, scikit-learn | `python face_indexer.py`, `python recluster.py` |
| `server/clip_indexer.py` | CLI data pipeline: CLIP image embeddings for semantic search | Python, torch, open_clip | `python clip_indexer.py` |
| `server/gps_backfill.py`, `prewarm_thumbs.py` | One-shot CLI maintenance jobs | Python | `python gps_backfill.py`, `python prewarm_thumbs.py` |
| `android/` | Mobile app | Kotlin 2.0, Jetpack Compose, Retrofit, WorkManager, ExoPlayer | `./gradlew assembleDebug` |
| `ios/` | Mobile app | Swift / SwiftUI, XcodeGen project | `xcodegen generate && xcodebuild …` (macOS only) |

All three clients (web, Android, iOS) talk to the same JSON API. The SQLite
file `server/cache/index.db` is the single source of truth; the CLI workers
write their own tables into it and the server reads them.

### Behaviour that decides what kinds of testing apply

- **Web app and API**: browse/search/view media, upload, trash/restore/delete,
  manual albums, face groups and person tags, sharing (public `/s/` links),
  editing (rotate, crop, colour), video playback with on-the-fly GPU
  transcode, accounts with admin/member roles, and an admin-only Locked
  folder with a server-side one-minute idle relock. → unit, integration,
  contract, end-to-end (browser), security, accessibility and performance
  testing all apply.
- **Background work inside the server**: startup scan, 60-day trash purge,
  content-hash backfill, thumbnail and CLIP warmers. → integration tests with
  a real temporary media library; concurrency tests.
- **CLI pipelines**: face clustering and CLIP embedding over the shared DB.
  → unit tests with synthetic embeddings, plus slow integration tests with the
  real models (the weights are cached locally and the machine has an NVIDIA
  RTX 5070 Ti).
- **Mobile apps**: gallery, viewer, albums, people, map, editor, settings,
  camera-roll backup with a server pre-flight de-duplication check. → JVM /
  XCTest unit tests for the pure logic, API contract tests against real
  server responses, and emulator end-to-end tests (Android).

## How to build, run and test each part locally

### Server

```bash
cd server
.venv/bin/pip install -r requirements.txt -r requirements-dev.txt
PHOTO_ROOT=/path/to/photos .venv/bin/python app.py
.venv/bin/python -m pytest                       # whole Python suite
```

Needs `ffmpeg`/`ffprobe` on `PATH` for video tests. Environment knobs the
tests rely on: `PHOTO_ROOT`, `CACHE_DIR`, `CHITRA_READONLY`, `LOG_REQUESTS`,
`GPU_BACKEND` (`cpu` makes video tests deterministic), `UNLOCK_IDLE_SECONDS`.

`app.py` reads its configuration into module globals at import time. The test
fixtures therefore re-point those globals (`MEDIA_ROOT`, `CACHE_DIR`,
`THUMB_DIR`, `PREVIEW_DIR`, `DB_PATH`, `READ_ONLY`, …) at a fresh temporary
library per test instead of relying on import order.

### Web app

No build. Served by the server at `/`. End-to-end tests start a real server
process (waitress) on a free port against a generated media library and drive
headless Chromium with Playwright.

### Android

```bash
cd android
./gradlew testDebugUnitTest          # JVM unit tests (pure logic)
./gradlew assembleDebug              # APK
../server/.venv/bin/python e2e/e2e.py   # emulator end-to-end (AVD photos_test, KVM)
```

JDK 21 is installed; the build targets JVM 17. The `photos_test` AVD
(Pixel 5, API 34, x86_64) exists and `/dev/kvm` is available.

### iOS

Builds only on macOS with Xcode (`xcodegen generate`, then `xcodebuild test`).
This Linux machine has no Swift toolchain and the Mac in `~/.ssh/config`
(`m5`) was unreachable during this work. The platform-independent logic
(URL building, content hash, backup planner, gallery sectioning, JSON
decoding) is compiled and run in a Linux Swift toolchain (Docker image
`swift`) where the sources allow it; everything that needs UIKit, SwiftUI,
PhotoKit or a simulator stays on the human checklist until it can be run on
the Mac.

## Existing tests at the start

| Suite | Runner | State at start |
| --- | --- | --- |
| `server/tests/test_api.py` | `unittest` (runs under pytest too) | 75 tests, all passing |
| `server/tests/bench_latency.py` | script against a live server | benchmark, not a test |
| `android/app/src/test/**` | JUnit 4 | 4 classes (BackupPlanner, ContentHash, Urls, UploadProgress), passing |
| `android/e2e/e2e.py` | script, emulator + throwaway server | backup flow end-to-end |
| `ios/ChitraTests/**`, `ios/Tools/LogicCheck` | XCTest / plain binary | not runnable on this machine |

## Tools chosen, and why

| Purpose | Server + web (Python / JS) | Android (Kotlin) | iOS (Swift) |
| --- | --- | --- | --- |
| Unit tests, mocking | **pytest** (already the de-facto runner: the existing `unittest` suite runs under it unchanged), `unittest.mock`, pytest's `monkeypatch` | **JUnit 4** (already used) with `kotlinx.coroutines-test`, **MockWebServer** for the HTTP layer | **XCTest** (already used); Linux Swift toolchain for the logic subset |
| Coverage | **coverage.py** via pytest-cov, branch mode | **JaCoCo** on the JVM unit tests | `xcodebuild -enableCodeCoverage` (on the Mac) |
| Property-based tests | **Hypothesis** | — (plain JUnit parameterised cases over generated inputs) | — |
| End-to-end | **Playwright** (headless Chromium) for the web app; **httpx** against a live server for API user journeys | existing **e2e.py** (adb + uiautomator on the `photos_test` emulator) extended with new flows | XCUITest on the Mac (listed on the human checklist) |
| Contract tests | Server responses for every client-used endpoint are recorded as JSON fixtures by the server suite (`contracts/`), so the clients decode *real* payloads | JVM tests decode the recorded fixtures with the app's own kotlinx-serialization models | Swift tests decode the same fixtures with the app's `Codable` models |
| Mutation testing | **mutmut** on the core server logic | — (not set up: the Android plugin for PIT needs build changes out of proportion to the few pure classes) | — |
| Security | **Bandit** (Python SAST), **Semgrep** (Python, JS, Kotlin, Swift rules), **pip-audit** (Python dependencies), security tests in pytest (auth matrix over every route and role, XSS, traversal, cookie flags) | Semgrep; **OSV** database queried for the resolved Gradle dependency tree | Semgrep |
| Accessibility | **axe-core** via axe-playwright-python on every main web view | Compose semantics checked in the human checklist; emulator run with TalkBack listed there | same, on the Mac |
| Performance | pytest latency budgets over a synthetic 20k-item library (index usage, page cost), existing `bench_latency.py`, a **Locust** file for load | emulator end-to-end timing thresholds (already in e2e.py) | — |

Why these:

- **pytest + Hypothesis + coverage.py + mutmut** are the standard Python stack,
  and pytest runs the existing `unittest` suite as-is, so nothing is rewritten.
- **Playwright** drives a real browser against a real server process; it can
  fast-forward the page clock, which the one-minute Locked-folder idle relock
  needs, and hosts axe-core for accessibility.
- **Contract fixtures recorded from the live server** are the cheapest way to
  catch the class of bug where a client model disagrees with what the server
  actually sends (a missing field, a `null` where the client expects a
  number), which unit tests on either side alone cannot see.
- **OSV** covers Gradle dependencies without the multi-gigabyte NVD mirror
  that OWASP Dependency-Check needs.

## Test layout

```
server/tests/
  conftest.py            shared fixtures: temp library, app globals, users, sessions
  support.py             media factories (JPEG/PNG/HEIC/video with EXIF, GPS, XMP)
  test_api.py            the pre-existing regression suite (kept)
  unit/                  pure functions, gpu.py, face clustering on synthetic data
  edge/                  malformed input, boundaries, Unicode, concurrency, property tests
  integration/           API behaviour through the Flask test client, workers, contracts
  e2e/                   live server + Playwright (web) and httpx user journeys
  security/              auth matrix, XSS, traversal, token handling
  perf/                  latency budgets on a synthetic large library
  a11y/                  axe-core on the web app
android/app/src/test/    JVM unit + contract tests
android/e2e/e2e.py       emulator end-to-end
ios/ChitraTests/         XCTest (Mac); Linux logic run via Docker
Makefile                 `make test-all` runs everything and prints a summary
```
