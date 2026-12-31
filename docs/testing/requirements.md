# Requirements

Numbered requirements for every part of Chitra. They describe what the
software is meant to do; where the code is the only source and the intent is
not certain, the requirement is marked **[ASSUMED]** and listed again at the
end for confirmation. Tests reference these IDs (see `traceability.md`).
Requirements the code did not meet when this was written are logged in
`bugs.md`.

Conventions: "item" is one row of `media` (a photo or video). "Visible" means
not trashed, not archived and not locked, unless stated otherwise. "Locked"
means `private_to` is set (the item is in someone's Locked folder).

---

## 1. Server — indexing (`REQ-SCAN`, `REQ-META`, `REQ-HASH`)

### Scanning

- **REQ-SCAN-001** On startup the server runs one scan of `MEDIA_ROOT` in the background; `POST /api/rescan` starts another and returns immediately with the scan state.
- **REQ-SCAN-002** Only files whose extension (case-insensitive) is in `PHOTO_EXTS` (`.jpg .jpeg .png .gif .webp .heic .heif .bmp`) or `VIDEO_EXTS` (`.mp4 .mov .m4v .mkv .avi .webm .3gp`) are indexed, as kind `photo` or `video`.
- **REQ-SCAN-003** Hidden files and folders (name starts with `.`) and AppleDouble files (`._*`) are skipped.
- **REQ-SCAN-004** An item's id is the first 16 hex digits of the SHA-1 of its absolute path, so it is stable across rescans and restarts.
- **REQ-SCAN-005** An item's folder album is its first path component under `MEDIA_ROOT`; files directly in the root belong to `_root`.
- **REQ-SCAN-006** A file whose path and mtime are unchanged since the last scan is not re-read.
- **REQ-SCAN-007** A file that changed on disk is re-read (dates, camera, GPS, size, dimensions, hash) while everything the user did to it is kept: trash state, archive flag, Locked-folder owner, share link, upload provenance (`uploaded`, `source_device`, `source_folder`) and `added_at`. Its cached renditions are dropped and `edit_version` goes up by one, so no cache shows the old picture; a new file that takes a deleted file's id continues that id's `edit_version`. Favourites, albums and tags are keyed by id and survive as well. **[ASSUMED]** for trash, archive, lock, share and `edit_version` (the code keeps only provenance and `added_at`).
- **REQ-SCAN-008** An indexed file that no longer exists is removed from the index and from every manual album.
- **REQ-SCAN-009** Only one scan runs at a time; a request while one is running does not start a second.
- **REQ-SCAN-010** If `MEDIA_ROOT` does not exist (drive unplugged) the scan does nothing and the index is left intact.
- **REQ-SCAN-011** `/api/health` reports scan progress: `running`, `scanned`, `total_seen`, `started_at`.
- **REQ-SCAN-012** A corrupt or unreadable media file never aborts a scan; it is indexed with whatever metadata could be read.
- **REQ-SCAN-013** A file that vanishes between listing and reading is skipped.
- **REQ-SCAN-014** What the user did to an item (Locked owner, trash date, archive flag, albums, share link, favourites, tags) outlives its file being away for a scan: when the same file returns to the same path it has all of it again, except that a trashed item's 60 days start again. It is never applied over a row the user has now. A different file at that path starts clean, unless the vanished photo was locked: then it starts in the same Locked folder, since it may be that photo, changed. **[ASSUMED]**
- **REQ-SCAN-015** A folder or file that cannot be read is not treated as deleted. **[ASSUMED]**

### Metadata

- **REQ-META-001** A photo's capture date comes from EXIF `DateTimeOriginal` (Exif sub-IFD), then `DateTimeDigitized`, then a top-level `DateTimeOriginal`, then `DateTime`.
- **REQ-META-002** Accepted date forms: `YYYY:MM:DD HH:MM:SS`, the same with dashes, either without seconds, and ISO 8601 with optional fraction and zone (`Z`, `±HH:MM`, `±HHMM`). A zoned value converts exactly to UTC; a naive one is local time.
- **REQ-META-003** Unset camera clocks (`0000:00:00 00:00:00`), empty strings, NULs and impossible dates (month 13, 31 February) give no date.
- **REQ-META-004** Without an EXIF date, the XMP packet within the first 512 KiB is searched for `exif:DateTimeOriginal`, `photoshop:DateCreated`, `xmp:CreateDate` or `exif:DateTimeDigitized`, in attribute or element form.
- **REQ-META-005** Without any capture date the file's mtime is used as `taken_at` when scanning and uploading. **[ASSUMED]** — see assumption A-1.
- **REQ-META-006** Camera make and model come from EXIF `Make`/`Model` (bytes decoded, NULs removed, trimmed, empty → none); for videos from the QuickTime `make`/`model` tags.
- **REQ-META-007** GPS coordinates come from the EXIF GPS IFD in decimal degrees, negative for `S` and `W`; for videos from the ISO 6709 `location` tag. Malformed GPS data gives no coordinates, never an error.
- **REQ-META-008** Videos record codec, bitrate and the displayed width/height (swapped for 90°/270° rotation metadata); a container creation date is used only if its year is 1980–2035.
- **REQ-META-009** `GET /api/media/<id>` returns the item's full row without the CLIP embedding, plus `place` (offline reverse geocode, cached per ~100 m) when it has coordinates, plus `exposure` for photos or `video` for videos, read from the file on demand.
- **REQ-META-010** Exposure display strings: `ISO 100`, `f/1.8`, `1/250 s` or `2 s`, `4.2 mm (26 mm equiv.)` (the equivalent only when it differs by ≥ 1 mm), lens model, `+0.7 EV`, flash `Fired` / `Did not fire`. Missing tags are absent.
- **REQ-META-011** Video display strings: duration `m:ss` or `h:mm:ss`, codec `H264 · 1920 × 1080`, frame rate to 4 significant digits (`29.97 fps`), bitrate `12.3 Mbit/s`.

### Content hash and de-duplication

- **REQ-HASH-001** `quick_hash` is SHA-256 over the 8-byte big-endian size, the first 256 KiB, and the 64 KiB starting at `max(256 KiB, size − 64 KiB)` when the file is larger than 256 KiB; the stream position is restored. The Android and iOS implementations produce the identical value for the same bytes.
- **REQ-HASH-002** An upload is a duplicate when a non-trashed item has the same content hash (any name, any folder), or the same name and size unless both hashes are known and differ.
- **REQ-HASH-003** `POST /api/upload/check {files:[{name,size,hash?}]}` answers, per entry in order, the existing id or `null`, plus an `exists` boolean list. More than 500 entries or a non-list → 400. A malformed entry answers `null` instead of failing the request.
- **REQ-HASH-004** A background job fills missing content hashes after the startup scan; when the hash scheme changes, every hash is recomputed. A missing file gets the sentinel `-` so the job cannot loop.

## 2. Server — renditions and playback (`REQ-THUMB`, `REQ-VIDEO`)

- **REQ-THUMB-001** `GET /api/media/<id>/thumb` returns a JPEG with max edge 480. `?w=` snaps up to the next of 32, 160, 480, 1024; anything larger gives 1024; a non-number gives 480.
- **REQ-THUMB-002** Photo renditions honour EXIF orientation and convert palette/alpha/CMYK images to RGB.
- **REQ-THUMB-003** Video thumbnails take a frame at 1 s, trying 5 s, 15 s and 0 s when the frame is dark (mean luminance ≤ 16); GPU decode first, CPU on failure.
- **REQ-THUMB-004** When a rendition cannot be made, a grey placeholder JPEG is served with a short cache lifetime (never `immutable`), and the failure is remembered so the source is not decoded on every view.
- **REQ-THUMB-005** Cache headers: with `?v=` `max-age` one year plus `immutable`; without it `max-age=600`; conditional requests are honoured (`304`).
- **REQ-THUMB-006** `GET /api/media/<id>/preview` returns a JPEG with max edge 2048 for photos (EXIF-rotated, HEIC flattened); for videos, the 1024 frame.
- **REQ-THUMB-007** Editing, rotating or deleting an item removes every cached size and the preview.
- **REQ-THUMB-008** `GET /api/clusters/<id>/thumb` returns the representative face with 20 % padding, at most 256 px, cached; 404 when the cluster, face or file is missing.
- **REQ-VIDEO-001** `GET /api/media/<id>/full` serves the original. For videos it honours HTTP Range: `bytes=a-b`, `bytes=a-` and the suffix form `bytes=-n` (the last n bytes), answering 206 with `Content-Range`, `Accept-Ranges` and `Content-Length`; an unsatisfiable range answers 416 with `Content-Range: bytes */<size>`.
- **REQ-VIDEO-002** `GET /api/media/<id>/stream.mp4` streams a fragmented MP4 (H.264 + AAC) with only the first video and first audio stream, no data or timecode tracks, capped at 1080p and never upscaled; if the GPU encoder produces nothing, the CPU encoder serves the same request.
- **REQ-VIDEO-003** `GET /api/media/<id>/play` redirects (302, `Cache-Control: no-store`, `X-Chitra-Play: direct|transcode`) to `/full` when the client can decode the codec (`h264` always, plus `?codecs=`), height ≤ 1080, 0 < bitrate ≤ `DIRECT_PLAY_MAX_BITRATE` and the container is mp4/m4v/mov; otherwise to `/stream.mp4`. Missing codec facts are probed once and stored.
- **REQ-VIDEO-004** `/play` and `/stream.mp4` answer 404 for photos and for missing files.
- **REQ-VIDEO-005** `GET /api/media/<id>/full?as=jpeg` converts non-browser photo formats (HEIC, BMP…) to JPEG, EXIF-rotated.

## 3. Server — browsing (`REQ-FEED`, `REQ-TL`, `REQ-MEM`, `REQ-SEARCH`, `REQ-ALB`, `REQ-CAM`, `REQ-MAP`)

- **REQ-FEED-001** `GET /api/media` paginates: `page` ≥ 1 (default 1), `per_page` clamped to 1–200 (default 60); returns `page`, `per_page`, `total`, `items`.
- **REQ-FEED-002** A non-numeric `page` or `per_page` answers 400, not a server error. **[ASSUMED]**
- **REQ-FEED-003** The default feed excludes trashed, archived and locked items and phone-backup uploads (`album = 'uploads'`).
- **REQ-FEED-004** Filters: `kind`, `album` (`uploads` = everything that came through `/api/upload`), `folder` (phone folder), `camera` (model, else make), `favorites`, `year`, `month` (calendar month in the server's local time), `dated`, `undated`, `archived`, `trashed` (admin only), `q`.
- **REQ-FEED-005** `q` matches file names case-insensitively, excludes undated items and, unless an album is given, uploads. `%` and `_` in `q` match themselves. **[ASSUMED]**
- **REQ-FEED-006** Order: default newest capture date first (file date when undated); `dated` by capture date; `undated` by file date; `sort=added` by when the item entered the library.
- **REQ-FEED-007** Each item carries `id, name, kind, ext, mime, size, taken_at, width, height, album, trashed_at, archived, edit_version, added_at, favorite`.
- **REQ-FEED-008** Paging through a stable library yields every item exactly once, and `total` equals the number of items across all pages.
- **REQ-TL-001** `GET /api/timeline` returns item counts per year and month, newest first, excluding locked items.
- **REQ-TL-002** Timeline counts agree with what the photo feeds show: trashed and archived items are not counted, and months use the same (local) calendar as the `year`/`month` filter. **[ASSUMED]**
- **REQ-MEM-001** `GET /api/memories` returns items from today's month and day in any year, grouped by year (newest first) with `month_day` `MM-DD`; trashed and locked items excluded.
- **REQ-MEM-002** "Today" and each item's day are both taken in the server's local time. **[ASSUMED]**
- **REQ-MEM-003** Archived items do not appear in Memories. **[ASSUMED]**
- **REQ-MEM-004** Each group is titled by CLIP zero-shot labelling when embeddings exist, else `Memories`; the endpoint works when the `clip_embedding` column does not exist.
- **REQ-MEM-005** A malformed `days` parameter answers 400, not a server error. **[ASSUMED]**
- **REQ-SEARCH-001** `GET /api/search_semantic?q=` ranks CLIP-embedded photos by cosine similarity to the text, best first; `top_k` clamped to 1–200 (default 80); returns `q`, `total`, `items`.
- **REQ-SEARCH-002** Blank `q` → 400; no embeddings (or no column) → 503; non-numeric `top_k` → 400. **[ASSUMED]** for `top_k`.
- **REQ-SEARCH-003** Search works whatever the number of embedded photos, including fewer than `top_k`.
- **REQ-SEARCH-004** Results exclude uploads, undated, locked and trashed items, including items trashed or locked after the model was loaded. **[ASSUMED]** for trashed.
- **REQ-SEARCH-005** The model is loaded once even when several first requests arrive together.
- **REQ-SEARCH-006** Text and images are embedded by the same model, configured to match its pretrained weights. **[ASSUMED]**
- **REQ-ALB-001** `GET /api/albums` lists folder albums (name, count, newest item as cover), sorted by name, then phone folders (`album: "uploads"`, `folder`, `device`, count, cover) sorted by count; trashed and locked items are not counted.
- **REQ-CAM-001** `GET /api/cameras` groups items by model (else make) with count, newest cover, `key` (what `?camera=` takes) and a friendly `label`: Apple → the model (`iPhone`), Samsung → `Samsung Galaxy (<model>)`, Google/Pixel → the model, otherwise `<make> <model>` without repeating the make, else `Unknown device`.
- **REQ-MAP-001** `GET /api/locations` lists every visible item that has coordinates (not trashed, not locked).
- **REQ-MAP-002** `GET /api/media_near?lat=&lng=&radius_km=` returns items within the radius (default 1 km, great-circle distance), nearest first, each with `distance_km`; missing or non-numeric coordinates answer 400. **[ASSUMED]** for the 400.

## 4. Server — changing the library (`REQ-TRASH`, `REQ-ARCH`, `REQ-FAV`, `REQ-UPLOAD`, `REQ-ORG`, `REQ-UALB`, `REQ-EDIT`)

- **REQ-TRASH-001** Trash sets `trashed_at`; restore clears it; single and batch forms; batch answers the number of rows changed.
- **REQ-TRASH-002** `POST /api/media/batch_delete` permanently removes the file, the index row, every rendition and album membership, only for items already in the Trash; answers how many were deleted. A file that cannot be removed leaves its row in place.
- **REQ-TRASH-003** Items trashed more than 60 days ago are purged by a daily background job, never in read-only mode.
- **REQ-TRASH-004** Permanent deletion (manual or automatic) also removes the item's favourite, person tags and face rows. **[ASSUMED]** (AGENTS.md says face memberships are removed.)
- **REQ-TRASH-005** The Trash listing is admin-only.
- **REQ-ARCH-001** `POST /api/media/<id>/archive` toggles the archive flag and answers the new state; archived items leave the default feeds and are listed with `?archived=1`; 404 for unknown ids.
- **REQ-FAV-001** `POST /api/media/<id>/favorite` toggles and answers the new state; `?favorites=1` lists favourites.
- **REQ-UPLOAD-001** `POST /api/upload` (multipart) accepts any number of files under any field names and answers one result per file.
- **REQ-UPLOAD-002** Directory components in a file name are discarded; nothing is written outside the library.
- **REQ-UPLOAD-003** Unsupported extensions are refused per file (`indexed: false, reason: "unsupported_ext"`), nothing is written.
- **REQ-UPLOAD-004** A duplicate (REQ-HASH-002) is not stored again; its result carries the existing id and `duplicate: true`.
- **REQ-UPLOAD-005** A file with a known camera (EXIF, else the uploading device from the `device`/`device_make` form fields) is filed into `<camera>/<YYYY>/<MM-Mon>/` by capture date; others into `uploads/<YYYY-MM-DD>/`. Name clashes get `_1`, `_2` … suffixes.
- **REQ-UPLOAD-006** Uploads are indexed immediately with `uploaded = 1`, `source_device`, `source_folder` and `added_at` = now, and appear in the Recently uploaded feed.
- **REQ-UPLOAD-007** Files are written to a hidden staging folder first, so a scan never sees a partial file; the request body limit is 8 GiB.
- **REQ-UPLOAD-008** A stored upload is never dropped from the index by a later scan (e.g. a name starting with `.`). **[ASSUMED]**
- **REQ-ORG-001** `POST /api/uploads/organize` moves uploads with a known camera into the camera scheme in the background, ids unchanged, under the scan lock; `GET` reports progress; unmovable files are skipped.
- **REQ-ORG-002** `POST /api/media/move {ids, album}` moves files to `<album>/<YYYY>/<MM-Mon>/` by capture date, ids unchanged; empty, `uploads`, `_root` and dot-prefixed names answer 400; characters illegal in folder names are stripped; missing files and others' locked items are skipped and counted.
- **REQ-UALB-001** Manual albums: create (name required, trimmed, cut to 120 chars, optional initial `media_ids`), get, rename, set cover (must be a member, else 400), add items (answers how many were new; unknown ids ignored), remove items, delete (photos stay).
- **REQ-UALB-002** `GET /api/user_albums` lists albums most recently changed first; with `?media_id=` each says whether it `contains` that item.
- **REQ-UALB-003** Album counts, covers and contents exclude trashed and locked items; a cover that is trashed falls back to the newest live member.
- **REQ-EDIT-001** `POST /api/media/<id>/edit` applies crop (in displayed orientation), auto-enhance and brightness/contrast/saturation/sharpness factors (1 = unchanged) to a photo, rewrites the file, bumps `edit_version`, invalidates renditions, and answers the new size and `edit_version`.
- **REQ-EDIT-002** An edited or rotated photo displays upright everywhere afterwards: the pixels are stored upright and the EXIF orientation tag no longer rotates them again.
- **REQ-EDIT-003** `POST /api/media/<id>/rotate` rotates clockwise by 90, 180, 270 or −90; other values answer 400, including non-numbers; videos answer 400; missing files 404.
- **REQ-EDIT-004** Invalid edit input (non-numeric factor, crop box not of four numbers or empty) answers 400 and leaves the file untouched. **[ASSUMED]**
- **REQ-EDIT-005** JPEG edits and rotations keep the EXIF metadata (camera, date, GPS).
- **REQ-EDIT-006** A move or deletion that overlaps an edit of the same photo waits for it: no stray copy is left and the index matches the file. **[ASSUMED]**

## 5. Server — people (`REQ-PEOPLE`, `REQ-FACE`, `REQ-CLIP`, `REQ-PASS`)

- **REQ-PEOPLE-001** `GET /api/clusters` lists face groups, named ones first alphabetically (case-insensitive), then unnamed ones by size; `[]` before the face indexer has run.
- **REQ-PEOPLE-002** Naming a group with a name another group has (case-insensitive) answers 409 with that group unless the request says `merge: true`, which merges them; a blank name clears the name.
- **REQ-PEOPLE-003** Merging moves every face, recomputes count, representative face and centroid, drops the source and clears both cover thumbnails; a bad target answers 400, an unknown source 404.
- **REQ-PEOPLE-004** A group's and a person's media lists are newest first and exclude locked and trashed items. **[ASSUMED]** for trashed.
- **REQ-PEOPLE-005** Manual people: create (idempotent by name, blank → 400), tag and untag items, list with counts, list a person's items.
- **REQ-PEOPLE-006** `GET /api/faces/status` reports processed photos, total photos, faces and groups; zeros before the indexer has run.
- **REQ-FACE-001** `face_indexer.py` detects faces in every unprocessed photo (EXIF-rotated, downscaled to 1280 px), storing box, score and embedding, and marks each photo processed even with no faces; `FACE_LIMIT` caps a run.
- **REQ-FACE-002** Clustering keeps distinct people distinct: tight DBSCAN cores merged by average linkage; faces below score 0.65 or smaller than 60 px are ignored; leftover faces join a group only within `FACE_ASSIGN_MAX`.
- **REQ-FACE-003** Names survive re-clustering: each name moves to the new group holding most of its faces, lands on at most one group, and earlier merges stay merged.
- **REQ-FACE-004** Incremental assignment files new faces into the nearest existing group within the threshold and leaves strangers unassigned.
- **REQ-FACE-005** Switching the recognition model drops the old embeddings and re-detects.
- **REQ-FACE-006** `recluster.py` re-clusters existing embeddings and clears cached group thumbnails.
- **REQ-CLIP-001** `clip_indexer.py` adds the embedding column if missing, stores a normalised 512-dimension float32 embedding for every photo lacking one, and marks unreadable photos (empty value) so they are not retried.
- **REQ-PASS-001** `GET /api/media/<id>/passport?size=` returns a square JPEG (200–1200 px, default 600) of the photo's best face on white, head about 58 % of the height; 404 for videos, missing files or no detected face; 503 when background removal is unavailable.

## 6. Server — accounts, Locked folder, sharing, modes (`REQ-AUTH`, `REQ-LOCK`, `REQ-SHARE`, `REQ-RO`, `REQ-HEALTH`)

- **REQ-AUTH-001** With no accounts the server is open; `POST /api/users` then needs no login and always creates an admin, whatever role is asked for.
- **REQ-AUTH-002** Once an account exists, every `/api` call except `/api/health`, `/api/login`, `/api/auth/state` and `/api/logout` needs a session, sent as `Authorization: Bearer <token>` or the `chitra_session` cookie; otherwise 401 with JSON `{ok:false, error}`. `/`, `/favicon.ico`, `/static/` and `/s/` stay public.
- **REQ-AUTH-003** Login with a wrong name or a wrong password answers the same 401, so names cannot be probed; success answers a random token and sets the session cookie (`SameSite=Lax`, one year, `HttpOnly`). **[ASSUMED]** for `HttpOnly`.
- **REQ-AUTH-004** Passwords are stored as salted scrypt hashes, compared in constant time, and must be at least 4 characters.
- **REQ-AUTH-005** Only admins list, create and delete accounts. A new account is admin only when the request asks for exactly `"admin"`; a taken name answers 409; an empty name or short password 400; admins cannot delete themselves; deleting an account ends its sessions and releases its locked items.
- **REQ-AUTH-006** `POST /api/users/me/password` needs the old password (403 when wrong) and a new one of at least 4 characters.
- **REQ-AUTH-007** Logout ends the session on the server and clears the cookie.
- **REQ-AUTH-008** Members may upload, favourite, create and fill albums, name people and share, but every DELETE, trash/restore/purge, edit, rotate, move, organise and rescan answers 403; members cannot list the Trash; `/api/auth/state` reports `can_delete: false` for them.
- **REQ-AUTH-009** Session tokens are not accepted from the URL and never appear in the request log. **[ASSUMED]**
- **REQ-AUTH-010** Changing a password ends that account's other sessions. **[ASSUMED]**
- **REQ-LOCK-001** Only admins have a Locked folder. Locking items, a manual album or a folder album sets the caller as owner and revokes share links.
- **REQ-LOCK-002** Locked items appear in no listing for anyone — feeds, search, albums, people, places, memories, timeline, cameras, public shares — except the owner's Locked view.
- **REQ-LOCK-003** Every per-item route answers 404 for a locked item unless the caller owns it and their session is unlocked.
- **REQ-LOCK-004** The owner unlocks with the account password (wrong → 403); every request touching locked content extends the unlock by `UNLOCK_IDLE_SECONDS`; after that long without one it relocks; `POST /api/locked/lock` relocks at once.
- **REQ-LOCK-005** Unlocking items or albums needs an unlocked session (401 otherwise).
- **REQ-LOCK-006** The owner's Trash shows their trashed locked items only while unlocked; no other account, admin or not, ever sees them.
- **REQ-LOCK-007** No other account can trash, restore, delete, move, tag, add to an album or share a locked item by any route, batch routes included.
- **REQ-LOCK-008** An item stays locked when its file changes on disk and the library is rescanned.
- **REQ-LOCK-009** The owner sees a locked album while their session is locked as sealed: no cover, a count, and its contents answer 401.
- **REQ-LOCK-010** Responses for a locked item are never stored by a browser or proxy (`Cache-Control: private, no-store`). **[ASSUMED]**
- **REQ-SHARE-001** `POST /api/media/<id>/share` mints (or returns the existing) public token of at least 96 bits; a locked item answers 403; `DELETE` revokes.
- **REQ-SHARE-002** `/s/<token>` shows the item with no login; `/s/<token>/file` serves it (HEIC as JPEG, videos with Range); unknown, revoked or locked → 404.
- **REQ-SHARE-003** `POST /api/user_albums/<id>/share` mints an album link `/s/a/<token>`; the page lists only the album's live, unlocked members; its thumb and file routes serve only members of that album.
- **REQ-SHARE-004** Every public page HTML-escapes file and album names.
- **REQ-SHARE-005** A locked album cannot be shared (403), like a locked item. **[ASSUMED]**
- **REQ-SHARE-006** Share tokens are not written to the request log. **[ASSUMED]**
- **REQ-RO-001** With `CHITRA_READONLY=1`, every mutating request answers 403 except the additive or reversible ones: rescan, upload and its check, organise, move, trash and restore (single and batch), favourite, face naming and merging, share links, people, manual albums, accounts, login/logout and the Locked-folder routes. The Trash is never emptied (batch delete refused, purge disabled).
- **REQ-HEALTH-001** `GET /api/health` needs no login and reports `ok`, `ui_version`, `media_root`, `media_root_exists`, `heic_supported`, `items_indexed`, `clip_indexed` and the scan state.
- **REQ-HTTP-001** Every response carries `Server-Timing: app;dur=<ms>`.
- **REQ-HTTP-002** Malformed input never causes a 500: bad numbers, missing parameters and non-JSON bodies answer 4xx. **[ASSUMED]**
- **REQ-HTTP-003** Requests that arrive together never fail because the index is busy, including the first ones against a brand-new index: the index is in WAL mode before the server answers anything. **[ASSUMED]**

## 6a. Google Photos (`REQ-GOOGLE`)

What Google allows (checked 2026-12): apps may add to a library, and read back only what the user picks by hand; a whole library comes out only as a Google Takeout export.

- **REQ-GOOGLE-001** An admin enters a Google OAuth client; a user then connects a Google account through Google's sign-in (state, PKCE, offline access), with only the "add" and "picker" scopes. Google returns people only to an https name or to localhost: any other address is refused with that explanation. Denied, expired and failed sign-ins are told apart.
- **REQ-GOOGLE-002** Client secret and refresh token live in `CACHE_DIR/google_photos.json` (mode 0600), never in the index database, an API answer or the log; tokens are sent to Google's hosts only. A callback works once, for the session's user who started it. Disconnecting revokes the token at Google. When Google ends the connection the user is asked to connect again and nothing queued is lost. The record of what was sent belongs to one Google account: another one starts afresh.
- **REQ-GOOGLE-003** Each account has its own connection, queue and picks; deleting the account ends and removes them. Members may connect, send and pick; client setup and Takeout are for admins. All of it works on a read-only library, since it only adds.
- **REQ-GOOGLE-004** `POST /api/google/export {ids | album_id, dry_run?}` queues items and answers `queued`, `bytes`, `already_sent`, `unsupported`, `unavailable`; a dry run changes nothing. An unchanged item is sent once; an edited one again. Create calls carry at most 50 items and never run side by side.
- **REQ-GOOGLE-005** The original bytes are sent; files over 16 MiB in resumable pieces that go on where a connection broke. The user sees count and size before anything is sent, since it uses their Google storage.
- **REQ-GOOGLE-006** Locked and trashed items are never sent, also when locked or trashed after they were queued or while they are being uploaded.
- **REQ-GOOGLE-007** Sending an album makes a Google album of the same name once and reuses it; items already in Google Photos are only added to it; an album deleted there is made again with all that was sent to it; an item deleted there is sent again.
- **REQ-GOOGLE-008** 429 is retried after 30 s or more, 5xx and lost connections after 1 s or more; at the daily limit the queue waits an hour and goes on. A refused file is marked failed with Google's reason and the rest goes on; a full Google account stops the queue. The queue survives a restart.
- **REQ-GOOGLE-009** `POST /api/google/pick` opens Google's picker; picked items are downloaded, dated (EXIF, else Google's date) and filed by camera, else under `Google Photos/<YYYY>/<MM-Mon>/`, so that they show in the main feed. An item picked before is not downloaded again.
- **REQ-GOOGLE-010** Google's copy of an item the library has is not added: same content; for picked items, which Google alters, also same name, same second and no more pixels. A Takeout original is always kept beside such a copy.
- **REQ-GOOGLE-011** A Takeout import reads every `.zip`/`.tgz` part in `<library>/.google-takeout`; only the Google Photos folder counts. Running it again adds nothing. Formats the library does not support are counted and reported.
- **REQ-GOOGLE-012** Date, place, favourite and archive state come from the JSON beside each photo, found through Takeout's renaming (46-character cut, `(1)` moved, `-edited`, live-photo films) and across parts; the file's own EXIF wins. Titled folders become albums, year folders do not; nothing is added to an album that has a public link. Exports are kept apart by the time in their names; where two JSONs contradict each other, neither gives a date.
- **REQ-GOOGLE-013** Items from Google's Locked Folder or bin are left out; an item in this library's trash is not brought back. A damaged part or file is reported and the rest imported; a photo whose JSON cannot be read is held back and reported, since it may be a locked one, and so is one without JSON while a part of its export is damaged or still arriving. When a missing part is added later, photos that came in without their JSON get their date, place and archive state from it, once; one that turns out locked or deleted at Google is reported by name; no entry is ever written outside the library.
- **REQ-GOOGLE-014** Archives can be added from the browser in pieces, going on after a lost connection, or copied into the folder. An import stops before the disk is full. Archives are deleted only on request.
- **REQ-GOOGLE-015** The web app has a Google Photos panel (setup, connect, progress, results, failures), "Send to Google Photos" for selections and albums, and says how a sign-in ended.

## 7. Server — hardware acceleration (`REQ-GPU`)

- **REQ-GPU-001** `detect_backend` honours `GPU_BACKEND` (a known name; an unknown one means CPU) and `USE_CUDA=0`; otherwise it picks the first backend in priority order whose encoder is listed and actually encodes a test clip, else CPU.
- **REQ-GPU-002** Transcode and thumbnail arguments per backend cap output at 1080p without upscaling; the CPU path always works.
- **REQ-GPU-003** `onnx_providers` honours `FACE_DEVICE` and `USE_CUDA=0`, only offers a provider that really runs, and always appends CPU.
- **REQ-GPU-004** `torch_device` prefers CUDA, then XPU, then MPS, then CPU.

## 8. Web app (`REQ-WEB`)

- **REQ-WEB-001** Opening the app shows the dated Photos grid with month headers from the capture date, loading 80 at a time as the user scrolls; the header shows item count and scan state.
- **REQ-WEB-002** The sidebar opens Photos, Search, Favorites, People, Albums, Cameras, Videos, Recently uploaded (grouped by upload day), Unknown-date photos and videos, Locked (admins only), Trash (admins only) and Account.
- **REQ-WEB-003** The viewer opens from a tile; arrows and ←/→ step through the loaded items (fetching more near the end); Esc, ✕ and browser Back close it; photos show the preview rendition; videos play through `/play` and fall back to the transcode once on a decode error.
- **REQ-WEB-004** Viewer actions: info panel, favourite, trash (with confirmation), share panel, download, add to album, ID photo, tag people; admins also lock and move.
- **REQ-WEB-005** Multi-select: the tile checkmark starts a selection, further clicks toggle; "Select all" selects every item of the current view (all pages) and nothing outside it; bulk trash, restore, delete forever (Trash), add to album, remove from album, move and lock/unlock act on exactly the selection.
- **REQ-WEB-006** Albums view: My albums (create, open, rename, share link, lock/unlock, delete), Phone folders, Folders. Every action works for any album name, including quotes, apostrophes and `<`/`&`.
- **REQ-WEB-007** Search uses smart (CLIP) search when the index exists and falls back to filename search otherwise or on error; input is debounced.
- **REQ-WEB-008** Upload by button or drag-and-drop accepts images and videos, reports how many were stored and how many were already in the library, then shows Recently uploaded.
- **REQ-WEB-009** Accounts: a 401 opens the sign-in box; a wrong login says so; sign out; change password; admins list, add and delete users; with no accounts the Account panel offers to create the first admin. Members never see delete controls, Trash or Locked.
- **REQ-WEB-010** The Locked view asks for the password on every open, pages through all locked items, and after one minute without user activity closes the view and relocks on the server.
- **REQ-WEB-011** People: named and unnamed groups; naming an unnamed group; confirmation before merging into an existing name; manual person tags, whose popup shows the tags already on the photo. **[ASSUMED]** for showing existing tags.
- **REQ-WEB-012** The page reloads itself when the server's `index.html` changes, but not during an upload or with the viewer open.
- **REQ-WEB-013** Accessibility: every control has an accessible name, images have alternative text, and the main views have no serious or critical axe-core violations. **[ASSUMED]**
- **REQ-WEB-014** Each view shows only its own content: an answer that arrives after the user has moved to another view, opened something else, or typed a newer search is dropped, never painted into the current screen. **[ASSUMED]**
- **REQ-WEB-015** An action that fails says so: an item that is no longer there (locked, deleted or trashed by someone else) is reported and taken off the screen, other failures show a message; nothing fails silently. **[ASSUMED]**
- **REQ-WEB-016** The viewer zooms a photo like Google Photos: the mouse wheel and a trackpad pinch zoom (up to 8x) around the pointer without zooming the page, a zoomed photo pans by dragging and never shows a gap at an edge, double-click toggles zoom, `+` `-` `0` zoom from the keyboard, two fingers pinch on a touch screen, the original replaces the preview past 1.5x, and the next photo opens unzoomed.

## 9. Performance and security (`REQ-PERF`, `REQ-SEC`)

- **REQ-PERF-001** On a 20k-item library, app time (Server-Timing) stays within: feed page 1 ≤ 30 ms, feed page 50 ≤ 40 ms, Recently uploaded ≤ 30 ms, health ≤ 60 ms, timeline ≤ 80 ms, albums ≤ 150 ms, cameras ≤ 300 ms, cached thumbnail p95 ≤ 60 ms (the budgets in `tests/bench_latency.py`).
- **REQ-PERF-002** Feed queries walk an index in order: no full scan and no temporary sort B-tree.
- **REQ-PERF-003** A 500-entry upload pre-flight check completes within 1 s on a 20k-item library. **[ASSUMED]**
- **REQ-SEC-001** No request can read or write outside `MEDIA_ROOT` and the cache: upload names, static paths, move targets, share routes.
- **REQ-SEC-002** Every user-controlled string is escaped where it is rendered: server pages and the web app, including inside inline event handlers.
- **REQ-SEC-003** SQL is parameterised; filter values cannot change a query.
- **REQ-SEC-004** Dependencies have no known vulnerabilities, or each is triaged in the report. **[ASSUMED]**
- **REQ-SEC-005** Static analysis (Bandit, Semgrep) shows no unexamined high-severity finding.

## 10. Android app (`REQ-AND`)

Source: `android/app/src/main/java/com/buildapp/photos/`. Note: the Android
section of `AGENTS.md` is out of date (it describes an `_ID` cursor and
10-file chunks); the backup requirements below follow the code.

### Browsing and viewing

- **REQ-AND-001** The Photos tab lists `/api/media` 80 at a time with month headers, infinite scroll, and filters All, Photos, Videos, Favorites, Uploads (by upload time), Unknown date, Archive, Trash (admins) and Locked (admins); it shows loaded/total counts and a Memories strip.
- **REQ-AND-002** Changing filter, query or smart-search mode while a page is loading always ends with the new list loaded (never a spinner that never ends); a page from an older request never lands in the new list.
- **REQ-AND-003** A list never shows the same item twice and never crashes on a repeated id (folder albums included); after trash, archive, lock or move, later pages neither skip nor repeat items.
- **REQ-AND-004** Loading, empty ("No items") and error states are shown; the error state names the server and offers Retry and Server settings.
- **REQ-AND-005** Search: filename search through `/api/media?q=`, smart search through `/api/search_semantic?top_k=200`; a 503 (no smart index) is reported as such, not as "Couldn't reach server". **[ASSUMED]** for the 503 wording.
- **REQ-AND-006** The viewer pages through the list; photos use the preview rendition, videos play in ExoPlayer through `/play` with the bearer token; favourite, archive, trash, restore, edit, rotate, add to album, move, lock and share act on the shown item and the list reflects the change.
- **REQ-AND-007** The favourite and archive buttons show the item's true state in every viewer (grid, albums, people, memories, map), so a tap never undoes an existing favourite or archive by mistake.
- **REQ-AND-008** Viewer actions that do nothing in a given context are not offered there (e.g. trash in a read-only list). **[ASSUMED]**
- **REQ-AND-009** Collections lists My albums (create, open, rename, share link, lock, delete), Phone folders, Folders, People (groups and their photos), Places (map) and shortcuts to Favorites, Videos, Recently uploaded, Unknown date, Archive, Trash and Locked.
- **REQ-AND-010** The editor shows the photo being edited, applies brightness, contrast, saturation, sharpness and auto-enhance through `/edit`, reports failures, and cannot be submitted twice at once.
- **REQ-AND-011** The map shows every located item and never crashes on out-of-range coordinates.
- **REQ-AND-012** Screen rotation, folding and theme changes keep the current screen and filter; the Locked view never leaks into the home grid.
- **REQ-AND-043** Every screen works in portrait and landscape and on both screens of a foldable: the viewer fills the screen and every action it offers can be reached; the photo grid, not the headers, fills a landscape screen. (Asked for by the owner, 2026-09-22.)

### Accounts and Locked folder

- **REQ-AND-020** Sign-in with name and password stores the token, which every request carries: Retrofit, image loading (Coil), video (ExoPlayer), upload and share downloads.
- **REQ-AND-021** A 401 on any screen asks the user to sign in (or, in the Locked folder, for the password) instead of showing an empty list or a raw error.
- **REQ-AND-022** Members never see delete, trash, edit, rotate or move controls, including before `/api/auth/state` has answered.
- **REQ-AND-023** The Locked folder asks for the password on every open; after the server's `unlock_idle_seconds` without a touch it calls `/api/locked/lock` and leaves, also while a viewer is open; leaving the Locked view by any route relocks.
- **REQ-AND-024** Sign-out and sign-in refresh every screen's permissions and contents.
- **REQ-AND-025** A token is only sent to the server it was issued by. **[ASSUMED]**

### Settings and backup

- **REQ-AND-030** The server URL field accepts `host:port`, `http://host:port` and a trailing slash; an invalid URL is refused with a message and is never stored, and the app never crashes on start because of a stored URL.
- **REQ-AND-031** Backup uploads the camera roll of the chosen phone folders (default: camera folders), photos and optionally videos, on Wi-Fi only when so set, periodically, when new media appears and on "Back up now".
- **REQ-AND-032** Nothing is uploaded twice: a local ledger per server records what was sent, and a pre-flight `/api/upload/check` (content hash + real size, 200 per call) skips what the server already has, e.g. after a reinstall.
- **REQ-AND-033** The content hash equals the server's `quick_hash` for the same bytes (REQ-HASH-001).
- **REQ-AND-034** Backed-up photos keep their location: the app reads original bytes (with `ACCESS_MEDIA_LOCATION`), so GPS survives and the hash matches the original. **[ASSUMED]**
- **REQ-AND-035** A file the server refuses (unsupported type, too large) is not re-sent on every run and does not stop the backup of the rest.
- **REQ-AND-036** Backup progress (status card, notification for 10+ items) counts only the selected folders and reflects the job actually running.
- **REQ-AND-037** A backup blocked by a 401 tells the user to sign in rather than retrying silently.
- **REQ-AND-038** Manual upload from the picker (up to 50 items) sends one request per file with device and folder, shows progress, and reports stored/duplicate/failed counts.

### Build and platform

- **REQ-AND-040** Debug launch extras (server URL, sign-in, backup switches) can only be used by the test harness, never by other apps on the phone; the APK handed to users is a release build. **[ASSUMED]**
- **REQ-AND-041** Cleartext HTTP is allowed for LAN servers.
- **REQ-AND-042** Min SDK 24, target SDK 34.

## 11. iOS app (`REQ-IOS`)

Source: `ios/Chitra/`. Feature-matched to Android; the same server rules
(REQ-AUTH, REQ-LOCK, REQ-HASH) apply.

- **REQ-IOS-001** Four tabs: Library (paged grid, 80 per page, pinned month headers, filters All/Photos/Videos/Favorites/Archived/Trash/Unknown/Uploads mapped to the same `/api/media` parameters as Android), Memories, Albums, Search.
- **REQ-IOS-002** The viewer stays open on the photo the user is looking at while the library changes underneath it (favourite, rotate, upload progress, banners).
- **REQ-IOS-003** Photos use the preview rendition with zoom; videos play through `/play` in AVPlayer with the bearer token, including videos the server transcodes (4K, high bitrate, non-mp4 containers).
- **REQ-IOS-004** Favourite, archive, trash, restore, rotate, adjust, add to album, lock and share work in every viewer they are offered in (Library, Albums, Memories, Search, Places), and the lists reflect the change.
- **REQ-IOS-005** Every screen distinguishes "empty" from "failed" and offers a retry on failure; smart-search errors other than 503 are not reported as "no CLIP index yet".
- **REQ-IOS-006** A 401 from an expired or revoked session asks the user to sign in; only a 401 on locked content asks for the Locked-folder password. Image loads, uploads, share downloads and video requests report a 401 too.
- **REQ-IOS-007** Members never see delete, trash, restore, rotate, adjust, rescan, album delete, album-item removal, Trash or Locked; signed-out users see no admin controls. **[ASSUMED]** for signed-out users.
- **REQ-IOS-008** Locked folder: the password on every open; relock (server call and leaving the screen) after the idle time, also while a viewer is open, on Back, on tab switch and when the app goes to the background; a privacy cover in the app switcher. **[ASSUMED]** for the triggers beyond idle.
- **REQ-IOS-009** Album screens never crash when an action completes after the user already left the screen (lock, unlock, delete).
- **REQ-IOS-010** The editor previews the current file (not a cached earlier render), reports failures, and refreshes the library after any change to the file.
- **REQ-IOS-011** Backup: plans from the chosen albums (default: camera roll), hashes with the server's `quick_hash`, pre-flights through `/api/upload/check` in chunks of 200, uploads one file per request with device, make and folder, and records each in a per-server ledger.
- **REQ-IOS-012** Backup honours Wi-Fi-only for every trigger (switching backup or an album on included) and for the whole run.
- **REQ-IOS-013** A file the server refuses, or that cannot be read, does not block the backup of the rest on later runs.
- **REQ-IOS-014** A background backup ends cleanly when iOS reclaims its time (expiration handler), and turning Auto backup off stops a run in progress.
- **REQ-IOS-015** Changing the server URL validates it and never sends the old server's token to the new one. **[ASSUMED]**
- **REQ-IOS-016** JSON decoding matches the server: every model decodes the recorded server responses (contract fixtures); a single malformed row does not silently empty a whole page. **[ASSUMED]** for the second half.
- **REQ-IOS-017** Debug launch hooks exist only in Debug builds.
- **REQ-IOS-018** Unversioned images (cluster covers, album covers, map pins) refresh after the underlying item changes, honouring the server's `max-age`.

## Assumptions to confirm

These are behaviours inferred from the code, a sibling client or common
photo-app practice. Each is marked **[ASSUMED]** above; please confirm or
correct.

| # | Requirement | Assumption |
| --- | --- | --- |
| A-1 | REQ-META-005 | A newly scanned or uploaded file with no capture date is dated by its file mtime (current behaviour), even though the web app treats "no date" as its own Unknown section and says the file date is never the capture date. The alternative is `mtime_fallback=False`, making such files Unknown-date. |
| A-2 | REQ-SCAN-007, REQ-LOCK-008 | When a file changes on disk and is rescanned, its trash state, archive flag, Locked owner, share link and `edit_version` are kept. |
| A-3 | REQ-FEED-002, REQ-MEM-005, REQ-SEARCH-002, REQ-MAP-002, REQ-EDIT-003/004, REQ-HTTP-002 | Malformed input answers 400, never 500. |
| A-4 | REQ-FEED-005 | `%` and `_` typed in a filename search match literally. |
| A-5 | REQ-TL-002 | Timeline counts leave out trashed and archived items and use local-time months. |
| A-6 | REQ-MEM-002, REQ-MEM-003 | Memories use the local calendar day and leave out archived items. |
| A-7 | REQ-SEARCH-004, REQ-PEOPLE-004 | Trashed items never appear in smart search, face groups or person lists. |
| A-8 | REQ-SEARCH-006 | CLIP is loaded with the activation its pretrained weights expect (`ViT-B-32-quickgelu` for the `openai` weights). |
| A-9 | REQ-TRASH-004 | Permanent deletion also removes favourites, person tags and face rows of the item. |
| A-10 | REQ-UPLOAD-008 | An upload whose name starts with `.` is still kept in the index after a rescan. |
| A-11 | REQ-AUTH-003 | The session cookie is `HttpOnly`. |
| A-12 | REQ-AUTH-009 | Tokens are never taken from the URL (`?session=`) and never logged. |
| A-13 | REQ-AUTH-010 | Changing a password signs out that account's other sessions. |
| A-14 | REQ-SHARE-005 | A locked album cannot be shared. |
| A-15 | REQ-WEB-011 | The web tag popup shows the tags already on the photo. |
| A-16 | REQ-WEB-013 | The web app has no serious or critical axe-core violations. |
| A-17 | REQ-PERF-003 | A 500-entry backup pre-flight answers within 1 s. |
| A-18 | REQ-AND-005, REQ-IOS-005 | Smart-search "not available" (503) is worded differently from "can't reach the server". |
| A-19 | REQ-AND-008 | Viewer actions that cannot work in a context are hidden there. |
| A-20 | REQ-AND-025, REQ-IOS-015 | A token is only ever sent to the server that issued it. |
| A-21 | REQ-AND-034 | Android backups keep GPS (read original bytes with `ACCESS_MEDIA_LOCATION`). |
| A-22 | REQ-AND-040 | The APK given to users is a release build, and the debug launch hooks cannot be triggered by other apps. |
| A-23 | REQ-IOS-007 | Signed-out users on iOS see no admin controls. |
| A-24 | REQ-IOS-008 | The iOS Locked folder also relocks on Back, tab switch and backgrounding, with a privacy cover. |
| A-25 | REQ-IOS-016 | One malformed row does not empty a whole page on iOS. |
| A-26 | REQ-HTTP-003 | Simultaneous requests never answer 500 because SQLite is busy. |
| A-27 | REQ-WEB-014 | A slow answer for a screen the user already left is dropped. |
| A-28 | REQ-WEB-015 | A failed action is reported to the user, never silent. |
