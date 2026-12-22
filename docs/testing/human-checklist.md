# Human checklist

What the automated suite cannot judge, and what needs hardware this machine
does not have: real phones, a Mac, the GPU under real load, your real
library, the ML models' judgement, how things look, and screen readers.
Each item says what to do and what "good" looks like. Tick the box when done;
note anything that does not look good in `bugs.md` (or tell me and I will).

Numbers in brackets point to `requirements.md` (REQ-…) and `bugs.md` (BUG-…).

---

## 0. Before you start

- [x] **0.1 Update the server's packages and restart it.** *Done 2026-09-22:
  Flask 3.1.3 and pillow-heif 1.8.0 installed, all server tests green on them,
  both `chitra.service` (port 8000) and `chitra-recovery.service` (8001)
  restarted and checked.* The pins in
  `server/requirements.txt` were raised to versions without known
  vulnerabilities, but the running server's venv was not touched.
  `cd server && .venv/bin/pip install -r requirements.txt`, then restart the
  server the way you normally run it.
  *Good:* the startup log shows `video backend: NVIDIA NVENC (CUDA)` on this
  machine and no traceback; `curl http://localhost:8000/api/health` answers
  `"ok": true`.
- [x] **0.2 Rebuild and hand out the Android app.** *Done 2026-09-22: 0.19
  (versionCode 19) at `/static/chitra-app.apk`; installing it on each phone
  is still a tap on the phone.* Bump `versionCode` /
  `versionName` in `android/app/build.gradle.kts`, `./gradlew assembleDebug`
  (without `-Pe2eHooks`: that flag is for the emulator tests only, BUG-042),
  publish the APK the way you do (`server/static/chitra-app*.apk`) and install
  it on every phone.
  *Good:* phones stay signed in after the update; they ask to sign in again
  only when you change the server address (BUG-057, by design now).
- [x] **0.3 Build and test the iOS app on the Mac.** *Done 2026-09-22 on the
  MacBook (macOS 27, Xcode 27): the app builds, and the 40 XCTests pass on the
  iPhone 16 simulator (iOS 18.6), twice; the app launches and reaches the
  server. The copy used is `~/chitra-qa` on the Mac.* `cd ios && xcodegen
  generate`, then `xcodebuild test -project Chitra.xcodeproj -scheme Chitra
  -destination 'platform=iOS Simulator,name=iPhone 16'` (or
  `./Tools/logic-check.sh` without a simulator runtime).
  *Good:* everything passes. The Swift in `UI/` was edited on Linux without a
  compiler (BUG-060 touched `AuthSession`, `Settings`, `ViewerView`), so this
  build is the first real check of those files.
- [ ] **0.4 Copy `server/cache/index.db` somewhere safe** before the
  destructive checks (trash, delete, organise).

## 1. The server on real hardware and your real library

- [ ] **1.1 Full scan of the real library.** Rescan (the web app's top bar,
  or `POST /api/rescan`) and watch `/api/health` → `scan`.
  *Good:* `items_indexed` ends close to the number of photo and video files on
  disk; the log has no traceback and no `database is locked`.
- [ ] **1.2 A brand-new install.** Start a second server on an empty
  `CACHE_DIR` and a copy of a few hundred files; open the web app at once, while
  the first scan runs, and reload it a few times.
  *Good:* no error box, no 500 in the log (BUG-046); the grid fills as the
  scan goes.
- [ ] **1.3 Video on the GPU.** Play a 4K HEVC phone clip, an old AVI and a
  long MKV in the web viewer and on each phone.
  *Good:* playback starts within about 2 s, no stutter, sound in sync, upright;
  `nvidia-smi` shows the encoder busy during the transcode; after closing the
  viewer `pgrep -a ffmpeg` shows nothing left running.
- [ ] **1.4 Every kind of file you really have** (HEIC, edited JPEGs, PNG
  screenshots, GIFs, panoramas, scans, old camera videos).
  *Good:* every tile shows the picture or the grey placeholder, never a broken
  image; "open original" never shows "Internal Server Error" (BUG-051).
- [ ] **1.5 Dates and time zones.** Look up a few photos and videos you know:
  one from a trip abroad, an iPhone video taken in the evening, a photo from a
  camera with a wrong clock.
  *Good:* the iPhone video sits on the day and near the time you shot it,
  next to photos from the same moment (BUG-059); the timeline months match.
- [ ] **1.6 Links in the library** (only if you use `ln -s`). Since BUG-052 a
  symbolic link that leads *outside* the library is ignored.
  *Good:* nothing you care about vanished. If it did, move or mount that
  folder inside the library instead of linking to it.
- [ ] **1.7 Disk full** (on a test machine only): fill the library disk and
  upload a photo from the web app.
  *Good:* a clear failure message; the server keeps running; no half-written
  file in the library.

## 2. Web app: look and feel

Use Chrome, Firefox and Safari on a desktop; Safari or Chrome on a phone.

- [ ] **2.1 Every view** (Photos, Search, Favorites, People, Albums, Cameras,
  Videos, Recently uploaded, Unknown date, Locked, Trash, Account).
  *Good:* tidy spacing and month headers, nothing overlapping, long names cut
  with "…", readable text on the dark background.
- [ ] **2.2 The viewer** with a portrait phone photo, a landscape one, a
  panorama and a HEIC; try ⤢ (original), ⤓, ⤴ and ⓘ.
  *Good:* always upright and sharp; HEIC opens in Chrome and Firefox (as JPEG)
  and in Safari; the info panel shows camera, lens, place and people.
- [ ] **2.3 A slow connection.** DevTools → Network → "Slow 3G", then click
  quickly between Albums, People, Search and Photos; open an album and leave
  before it loads; tap ★ twice fast.
  *Good:* each screen only ever shows its own content (BUG-047); the star
  ends as the server has it (BUG-054).
- [ ] **2.4 On a phone browser.**
  *Good:* every viewer button can be tapped (the toolbar wraps, BUG-055).
  Known and not a bug by the requirements: the web layout is desktop-first
  (the sidebar takes a lot of a phone screen, no swiping between photos).
  Decide whether phones should use only the apps.
- [ ] **2.5 Two browsers, one account.** Change the password in one.
  *Good:* the other asks you to sign in, not for the Locked-folder password
  (BUG-048). A photo someone else just locked or deleted says "no longer
  available" instead of doing nothing (BUG-049).
- [ ] **2.6 Drag-and-drop upload** of about 20 mixed files, including iPhone
  HEICs, a large video and a file that is already in the library.
  *Good:* the counts are right, duplicates are reported as already there, and
  Recently uploaded shows the new ones first.
- [ ] **2.7 Share links**, opened on a phone on mobile data (if the server
  is reachable from outside).
  *Good:* the shared item or album and nothing else; after revoking, the link
  answers "not found".

## 3. Web accessibility with real assistive technology

The axe-core checks pass; these need a person.

- [ ] **3.1 Keyboard only.** Tab through the sidebar and the grid, Enter
  opens a photo, ←/→ step, Esc closes; open the sign-in, Locked-password and
  album dialogs.
  *Good:* a visible focus ring at every step; focus lands in each dialog and
  comes back where it was.
- [ ] **3.2 A screen reader** (NVDA + Firefox on Windows, or VoiceOver +
  Safari).
  *Good:* photos are announced by name; every icon button says what it does;
  form fields have their labels.
- [ ] **3.3 Zoom to 200%**, and a high-contrast mode.
  *Good:* nothing essential cut off or unreadable.

## 4. Android on real phones

Ideally one recent phone (Android 14) and one old one (Android 8–10).

- [ ] **4.1 Permissions.** Fresh install; on Android 14 choose "Select photos"
  (partial access) once, and "Allow all" once.
  *Good:* with partial access only the chosen photos are backed up and the app
  says why; with full access everything in the chosen folders is.
- [ ] **4.2 Backup for real.** Backup on (Wi-Fi only), take 5 photos with
  location on and a 1-minute 4K video, wait up to 15 minutes.
  *Good:* all arrive in Recently uploaded with their location on the map
  (BUG-040); the video plays; a progress notification for 10 or more items;
  the next run sends nothing again.
- [ ] **4.3 Backup interrupted.** Airplane mode in the middle of an upload,
  a reboot during a backup, battery saver on.
  *Good:* it carries on later; no duplicates and no broken files on the
  server.
- [ ] **4.4 Rotate, fold, switch dark mode** on the Photos grid, in the
  viewer, in the Locked folder, in an album and in Settings.
  *Good:* you stay on the same screen; locked photos never show on Photos
  (BUG-056).
- [ ] **4.5 Locked folder privacy.** Open it; leave the phone for a minute;
  also press Home while it is open and look at the Recents screen.
  *Good:* it closes after a minute idle; Recents shows no locked photo
  (suspected: no FLAG_SECURE, REQ-AND-023).
- [ ] **4.6 Server address.** Type a wrong address, then a different server,
  then the right one.
  *Good:* a clear message for the wrong one, no crash; the other server never
  gets your session (BUG-057); after coming back you are asked to sign in.
- [ ] **4.7 Session ended elsewhere.** Change the password on the web; on
  the phone open Collections, then Albums "See all" and People "See all".
  *Good:* the sign-in box everywhere (Collections is fixed, BUG-058; the See-all
  screens are suspected to show a raw error, REQ-AND-021).
- [ ] **4.8 A member account on the phone.**
  *Good:* no trash, delete, edit, rotate or move controls anywhere, not even
  for a moment after starting the app (suspected, REQ-AND-022).
- [ ] **4.9 TalkBack and the largest font size.**
  *Good:* every button is announced by what it does; no clipped text.
- [ ] **4.10 Viewers opened from Places (map) and Memories.** Try Trash and
  Archive there.
  *Good:* they work, or are not offered (suspected no-op, REQ-AND-008).

## 5. iOS on a Mac and an iPhone

- [ ] **5.1 Build and tests on the Mac** (0.3).
- [ ] **5.2 Changing the server address** from Settings.
  *Good:* the app asks to sign in again, and the second server never
  receives your session: watch its log, or a proxy such as Proxyman
  (BUG-060).
- [ ] **5.3 The suspected iOS bugs** (`bugs.md`, bottom). On a device:
  - favourite a photo in the viewer: it stays open (REQ-IOS-002);
  - play a 4K HEVC clip, an MKV and an AVI (REQ-IOS-003);
  - end the session from the web: the app asks to sign in, not for the
    Locked password (REQ-IOS-006; the web app had exactly this, BUG-048);
  - Wi-Fi only on, switch backup on while on mobile data: nothing uploads
    (REQ-IOS-012);
  - start a large backup and lock the phone for 30 minutes: it ends cleanly
    and resumes (REQ-IOS-014);
  - lock or delete an album and leave the screen before it finishes: no crash
    (REQ-IOS-009);
  - edit a photo twice: the preview shows the latest edit (REQ-IOS-010);
  - signed out: no Trash or Rescan (REQ-IOS-007).
- [ ] **5.4 Photos access "Limited".**
  *Good:* only the selected photos are backed up.
- [ ] **5.5 VoiceOver, the largest Dynamic Type, and the app switcher** while
  the Locked folder is open.
  *Good:* everything is announced and readable; no locked photo in the app
  switcher.

## 6. Search, faces and memories: quality needs your eyes

- [ ] **6.1 Smart search.** Ten searches whose answers you know ("beach",
  "dog", "birthday cake", "snow", a car, a place).
  *Good:* most of the first ten results fit. Also check REQ-SEARCH-006: the
  CLIP model loads with a QuickGELU mismatch warning; try whether
  `ViT-B-32-quickgelu` gives better results (it needs `clip_indexer.py` to be
  run again on the whole library).
- [ ] **6.2 Faces.** Run `face_indexer.py`, then look at People.
  *Good:* no group mixes two people (siblings are the hard case), no one is
  split over many groups; names and merges survive `recluster.py`.
- [ ] **6.3 Memories.** "On this day" titles fit the photos of each year.

## 7. Security on the real deployment

- [ ] **7.1 From another machine on the network**, with accounts set up:
  `curl http://<server>:8000/api/media`.
  *Good:* 401. `/api/health` answers without a login and shows the library
  path: decide whether that is acceptable.
- [ ] **7.2 Twenty wrong passwords in a row.**
  *Known:* there is no rate limit and passwords can be 4 characters (open
  risks in `report.md`). Decide whether that is fine for your network.
- [ ] **7.3 Request size.** Every route accepts bodies up to 8 GiB (needed
  for video uploads). A reverse proxy with smaller limits for everything but
  `/api/upload` would stop a memory-hungry request to `/api/login`.
- [ ] **7.4 If the server is reachable from the internet:** HTTPS in front of
  it. The session cookie is never marked `Secure`, so over plain HTTP anyone
  on the path can read it (an open risk in `report.md`).

## 8. Your data

- [ ] **8.1 Restore test.** Stop the server; copy `cache/index.db` and the
  library to another machine; start there with `PHOTO_ROOT` pointing at the
  copy.
  *Good:* favourites, albums, people, the Locked folder and share links are
  all there.
- [ ] **8.2 Organise uploads** (admin) on the real library.
  *Good:* phone uploads move into `<camera>/<year>/<month>` folders; nothing
  lost; favourites, albums and faces stay attached.
- [ ] **8.3 Trash.** Empty one test photo from the Trash.
  *Good:* only that file is gone from disk; everything else is untouched.
