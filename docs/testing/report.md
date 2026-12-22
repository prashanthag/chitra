# Test report

The QA pass over Chitra (server, web app, Android and iOS clients), phases
0–7, on branch `qa/test-suite`. Companion documents:
[overview](overview.md) · [requirements](requirements.md) ·
[traceability](traceability.md) · [bugs](bugs.md) ·
[human checklist](human-checklist.md).

## Summary

- **One command runs everything:** `make test-all` (subsets:
  `make test-all ONLY=unit,edge`; with mutation testing: `MUTATION=1`).
  Also `make repeat-runs` (every suite 5× in random order), `make mutation`,
  `make security`, `make traceability`.
- **Result of the final run: all green**, 1,255 tests across 11
  categories (table below).
- **60 product bugs found, logged and fixed** (5 critical, 16 high,
  20 medium, 19 low): 44 by the requirement tests (Phase 4), 3 while
  validating the tests (Phase 5: BUG-045, BUG-046, BUG-059), 13 by
  exploratory testing (Phase 6: BUG-047–058, BUG-060). Another 12 are
  suspected from code review but need a phone or a Mac to confirm (bottom of
  `bugs.md`, and on the human checklist).
- **Requirements:** 209, of which 191 have at least one test; the
  uncovered ones are listed below with the reason.
- **Coverage:** Python 92.3% (branch-aware; the business logic in `app.py`
  and `face_indexer.py` above 90% of branches); Android `api/` 78.8% and
  `data/` 25.0% of branches (JaCoCo; the UI is covered by the emulator
  journey instead); iOS: the model/logic layer only (40 XCTests on Linux).
- **Mutation score (core logic): 91.2%** (target 80%; 91.3% counting the
  four survivors killed after the final run); first run 84.8%, raised by
  tests written for the survivors.
- **Flaky tests: none.** Two rounds of five random-order runs of every suite
  (before and after Phase 6) gave identical results; the one intermittent
  failure seen was a product bug (BUG-046), not a test problem.

## Results by category

| Category | Status | Passed | Failed | Skipped | Time |
| --- | --- | --- | --- | --- | --- |
| unit | PASS | 306 | 0 | 0 | 9.4 s |
| edge | PASS | 196 | 0 | 0 | 9.9 s |
| integration | PASS | 376 | 0 | 0 | 13.5 s |
| e2e (web, Playwright) | PASS | 53 | 0 | 0 | 24.9 s |
| security | PASS | 189 | 0 | 0 | 9.3 s |
| performance | PASS | 11 | 0 | 0 | 6.7 s |
| accessibility | PASS | 10 | 0 | 0 | 12.4 s |
| android-unit | PASS | 44 | 0 | 0 | 4.9 s |
| android-e2e (emulator) | PASS | 30 | 0 | 0 | 308.6 s |
| ios-logic (XCTest on Linux) | PASS | 40 | 0 | 0 | 5.8 s |
| static-security | PASS | 0 open, 23 triaged | | | 60.8 s |
| **Total** | **ALL GREEN** | **1255** | **0** | **0** | |

From `make test-all`, 2026-09-22; machine-readable in `last-run.json`. The
23 triaged static findings are listed with their reasons in
`tools/security_baseline.json`: SQL built only from code constants, the
SHA-1 path id, binding 0.0.0.0 for LAN phones, argv-list subprocess calls in
tooling, and parsing the test run's own JUnit XML. pip-audit and OSV report
no known vulnerability in the pinned server packages or the Android app's
dependencies.

Categories: **unit** (pure logic), **edge** (property-based and malformed
input, concurrency), **integration** (routes against a real SQLite index,
real ffmpeg, recorded API contracts), **e2e** (the web app in Chromium via
Playwright against a live server), **security** (auth matrix, sessions,
Locked-folder isolation, injection and escaping), **performance** (latency
budgets on a 20k-item library), **accessibility** (axe-core on every view,
keyboard use), **android-unit** (JVM + Robolectric: API client, contracts,
backup logic, view model), **android-e2e** (the real app on an emulator
against a live server: backup, albums, accounts, Locked folder, rotation,
session handling), **ios-logic** (XCTest on Linux in Docker: models,
contracts, hashing, backup planning, auth), **static-security** (Bandit,
Semgrep, pip-audit, OSV).

## Coverage

**Python** (coverage.py, branch-aware, every server test category, the
live-server process included):

| Module | Coverage | Branches |
| --- | --- | --- |
| `app.py` (server and business logic) | 93.8% | 666/736 (90.5%) |
| `face_indexer.py` (face clustering) | 92.3% | 88/96 (91.7%) |
| `gpu.py` (hardware selection) | 82.7% | 47/50 (94.0%) |
| `recluster.py` | 95.5% | 3/4 |
| `gps_backfill.py` | 87.8% | 8/10 |
| `prewarm_thumbs.py` | 78.0% | 10/14 |
| `clip_indexer.py` | 75.0% | 9/14 |
| **Total** | **92.3%** | **831/924 (89.9%)** |

What is not covered is mostly code that needs the real models or GPU:
InsightFace detection and the indexers' main loops.

**Android** (JaCoCo over the JVM tests): `api/` 78.8% of branches, `data/`
25.0%, `ui/` 1.0% (4.2% overall). Until this report, JaCoCo recorded nothing
for code run under Robolectric; applying Gradle's `jacoco` plugin with
`includeNoLocationClasses` fixed that (`data/` went from 5.8% to 25.0%).
The rest of `data/` (the backup worker, MediaStore access, the debug
hooks) and the Compose screens in `ui/` run in the 30-step emulator journey,
where JaCoCo is not collected.

**iOS**: 40 XCTests over the model and logic layer (models, contracts,
hashing, backup planning, gallery sectioning, auth, URLs), compiled and run
on Linux. The SwiftUI layer needs a Mac (human checklist 0.3, 5).

## Mutation testing

`make mutation` runs mutmut 3.8 over the core logic of `app.py`, `gpu.py`
and `face_indexer.py` (the `CORE` list in `tools/mutation.py`: date and
EXIF parsing, hashing, ids and filing, visibility and permission rules,
input validation, Range serving, deletion, renditions, library-path checks,
GPU selection, face clustering). Route handlers and other decorated
functions are skipped by mutmut itself; their behaviour is covered by the
integration and security tests.

| Run | Killed | Survived | Score |
| --- | --- | --- | --- |
| First full run (Phase 5) | 2297 | 412 | 84.8% |
| After tests for the survivors | 2516 | 278 | 90.1% |
| Final (this report) | 2548 | 246 | 91.2% |

After the final run, the four survivors in `gpu.transcode_args` turned out
not to be equivalent (`-bufsize 8m` means 8 *milli* to ffmpeg; encoder
preset names are matched exactly). A new test pins those values and fails
under each of the four mutants, which gives 2552 killed, 242 surviving,
91.3%.

Every survivor of the first run was read. Where it showed a gap, a test
now pins the behaviour (face clustering tunables, the 60 px face edge,
cover choice and cosine merging, direction-not-length assignment, GPU names,
date suffixes and offsets, exact GPS maths, passport headroom, log
redaction, edit-factor bounds and messages, face-group clean-up on delete,
Range edge cases, a dim video opening, iPhone QuickTime keys, JPEG
conversion of transparent images, safe download names). Three findings came
out of it: **BUG-045** and **BUG-059** (product bugs), and two of my own new
face tests that could never fail (each face was drawn around a different
random person, so no group could form whatever the setting); they were
rewritten and now fail under the mutant they target.

**Survivors judged acceptable** (the remaining 242), by kind:

- **Equivalent, no observable difference:** upper/lower case inside SQL
  strings (SQLite keywords and identifiers are case-insensitive); `sqlite3.Row`
  keys and HTTP header names (both case-insensitive); codec names
  (`"UTF-8"`, `"ASCII"`, `"jpeg"`); `float("INF")`; `subprocess` `text=`
  (`json.loads` accepts bytes) and `timeout=`; numpy default dtypes;
  `n_jobs`; `commit=` inside one transaction; Flask `send_file` defaults
  (`conditional=True`, mimetype and download name derived from the path);
  `direct_passthrough`; Range values that are unreachable once the header
  did not match (`bytes=-0` gives 416 either way); `quick_hash` reading
  "the rest" after seeking to the tail (the rest *is* the tail); aliases that
  already map `cpu` to the CPU provider; date formats that the ISO parser
  also accepts.
- **Log text only:** `print` messages and counters that are only printed.
- **Unreachable with real data:** a non-Apple make with an iPhone model
  (the fallback label is the model anyway), zero-length centroids, faces
  without a score (the indexer always stores one), a 1-byte cached
  thumbnail, a histogram summing to zero, an EXIF tag stored as an empty
  tuple, bitrates of exactly 1 b/s, float distances exactly equal to a
  threshold.
- **Cosmetic:** JPEG quality 90 vs 91, the wording or capitalisation of an
  error message whose status code and key phrase are asserted.

## Flakiness

`make repeat-runs` (`tools/repeat_runs.py`) runs every suite five times,
each server/web run in a new pytest-randomly order across 8 xdist workers,
the perf budgets alone, the Android JVM tests with `--rerun` (JUnit's order
is fixed), the iOS XCTests (`swift test --parallel`, order varies) and the
emulator journey. A test is flaky when its outcome differs between runs.

| Round | Tests per run | Seeds | Flaky | Always failing |
| --- | --- | --- | --- | --- |
| Phase 5 | 1114 | 1196012168, 1831314088, 846677709, 896487739, 424363729 | 0 | 0 |
| After Phase 6 | 1247 | 534445350, 2009651920, 1920809328, 2046538899, 1398894901 | 0 | 0 |

The eight tests added after the second round (clustering edge cases and
the exact ffmpeg settings) were run in five random orders on their own.

Before the first round, two of about ten random-order runs failed with
`database is locked` in the concurrency tests. It was a product bug: a new
index starts in rollback-journal mode and the first simultaneous requests
race to switch it to WAL (BUG-046). No test was changed to make it pass.

## Tests that could never fail

`tools/assertion_audit.py` checks every Python, Kotlin and Swift test for:
no assertion at all, always-true assertions (`x == x`, a non-empty tuple,
`assertTrue(true)`), catch-all handlers that swallow failures, and
`pytest.raises(Exception)`. Findings: two Kotlin tests that only checked
"does not throw" (`PhotoApiCreateTest`, `ContractDecodingTest.rescan`), now
asserting the decoded values and the request paths. Earlier phases had
already replaced two self-comparisons in Kotlin tests and the always-pass
steps in the emulator script. Mutation testing caught two more (above).

## Test defects fixed along the way

Not product bugs, so not in `bugs.md`:

- The legacy `unittest` suite leaked changes to its shared fixture library
  between tests (moves, uploads, edits, read-only mode), and one test relied
  on a table another test created. Each now restores the library, and the
  test creates its own table.
- Under mutmut the suite runs twice in one process. That exposed tests that
  assumed a fresh process (a hard-coded `user_id = 1`, an absolute
  `edit_version`); they now look the values up. Concurrency tests that race
  real threads are marked `timing` and left out of mutation runs, where
  tracing makes SQLite's 5 s busy wait run out.
- `android/e2e/e2e.py` counted harness steps as passing checks, and had a
  Settings step that could not fail. Those are now plain log lines, and the
  step checks something real.
- `tools/security_scan.py` keyed accepted findings by line number, so any
  edit reopened them; findings are now keyed by the flagged source line.

## Exploratory testing (Phase 6)

Tried as a curious, slightly adversarial user, with Playwright against a
live server and adb on the emulator. Probes:

- **Web.** Slow answers for a screen already left; the viewer with Back and
  Forward; two tabs and two accounts (password change, deleted account,
  item locked while viewed); 21 kinds of odd files; 24 oversized or odd
  requests; double taps; 40 frantic view switches; a phone-sized touch
  screen.
- **Android.** Rotation inside the Locked folder; photos at the poles; an
  ended session; a newly typed server address.

Findings, each now an automated regression test (all in `bugs.md`):

| Bug | Found |
| --- | --- |
| BUG-047 (medium) | late answers painted into the current screen: album items and the album's Delete button on Photos, mixed search results, search results in Videos |
| BUG-048 (medium) | an ended session asks for the Locked-folder password, not for sign-in |
| BUG-049 (low) | actions on an item that just went fail silently |
| BUG-050 (low) | a file name with a line break cannot be opened (500) |
| BUG-051 (low) | a damaged photo opened as JPEG, or a shared damaged HEIC, answers 500 |
| BUG-052 (medium) | a symbolic link in the library publishes any file on the server |
| BUG-053 (low) | deeply nested JSON answers 500 on 14 routes, login included |
| BUG-054 (low) | a double-tapped ★ can show the wrong state; a slow answer lights the next photo's star |
| BUG-055 (low) | the viewer's Trash button is off-screen on a phone |
| BUG-056 (high) | Android: rotating in the Locked folder puts locked photos on the Photos tab |
| BUG-057 (high) | Android: the session token is sent to any newly typed server address |
| BUG-058 (medium) | Android: an ended session shows an empty Collections tab |
| BUG-060 (high) | iOS: the same token leak as BUG-057 |

Checked and fine: Back/Forward through views and the viewer, trash from the
viewer, 1M-id batch requests, `../` in upload and move targets, absurd page
and size parameters, NFC/NFD twin names, HTML in names (escaped), CMYK,
16-bit, animated and 1-pixel images, audio-only video, extreme map
coordinates on Android.

Observations, not bugs against a requirement: see the open risks below.

## Uncovered requirements

18 of 209 have no automated test here; each is on the human checklist:

- **REQ-SEARCH-006**: whether CLIP is configured as its weights expect
  needs the real model and a quality comparison (checklist 6.1).
- **REQ-AND-008, REQ-AND-022, REQ-AND-024, REQ-AND-036, REQ-AND-037**:
  Android screen behaviour (actions offered per viewer, member controls
  before the auth state arrives, refresh after sign-in, backup progress
  notification, the worker on a 401). Three are on the suspected-bug list;
  all need Compose UI tests or a device (checklist 4.2, 4.7, 4.8, 4.10).
- **REQ-IOS-002, -005 to -010, -012 to -014, -017, -018**: SwiftUI screens,
  background tasks, AVPlayer and the Photos framework, none of which build
  on Linux (checklist 5).

## Open risks

1. **Upgrade: done on 2026-09-22.** The venv now has the pinned versions
   (Flask 3.1.3, pillow-heif 1.8.0), both services were restarted, and
   Android 0.19 is published. Phones still need to install it. While doing
   this, the main server turned out to have been down since 15 September: a
   stray `python3 -m http.server 8000` (started to hand out another app's
   APK) held its port, so `chitra.service` failed 60,489 restarts. It was
   stopped and the server is back.
2. **iOS: built and tested on the Mac on 2026-09-22** (macOS 27, Xcode 27).
   The whole app compiles, including the Swift edited on Linux; the 40
   XCTests pass on the iPhone 16 simulator (iOS 18.6), twice; the app
   launches and reaches the server. The first Mac run caught a test-order
   dependency in one of the new auth tests (it restored `Auth.origin` through
   its fallback getter), fixed in the test. iOS UI behaviour still needs a
   person (checklist 5).
3. **12 suspected Android/iOS bugs** need a device or a Mac to confirm
   (`bugs.md`, bottom).
4. **Authentication strength.** No rate limit on `/api/login`; passwords of
   4 characters are accepted; the session cookie is never marked `Secure`,
   so over plain HTTP (the LAN default) it can be read by anyone on the path.
5. **Request size.** Every route accepts bodies up to 8 GiB (for video
   uploads). A 50 MB JSON login body is parsed in full (+48 MB of memory for
   one request).
6. **`/api/health` is public** and reveals the library path.
7. **Unbounded names.** A 1 MB album name, and names containing NUL or line
   breaks, are accepted and returned in every album list. A zero-byte upload
   is stored as a photo.
8. **Moving a file keeps its id**, so a new file later created at the old
   path gets the same id as the moved one.
9. **Read-only mode** refuses archive but allows trash, an odd pair to
   allow.
10. **The web app is desktop-first.** On a phone the sidebar takes much of
    the screen and there is no swiping between photos.
11. **Smart-search quality is unmeasured** (REQ-SEARCH-006): CLIP loads
    with a QuickGELU mismatch warning, so the model may not be configured
    as its weights expect. Comparing needs a re-index (checklist 6.1).
12. **Symbolic links** that lead out of the library are now ignored
    (BUG-052). Anyone who linked in files from another disk must move or
    mount them inside the library instead.

## What to do next

1. Work through [human-checklist.md](human-checklist.md), starting with
   section 0: upgrade the server's venv and restart; rebuild and hand out
   the APK; build and test iOS on the Mac.
2. Decide on the open risks above (4–7 are one-line server changes each,
   once decided).
3. Keep `make test-all` green: it is the gate for every change. Run
   `make repeat-runs` and `MUTATION=1 make test-all` before releases.
