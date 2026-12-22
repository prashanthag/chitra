# Bugs

Every product bug the QA pass confirmed with a failing test, logged before it
was fixed. Each entry names the requirement it violates, how to reproduce it,
the root cause and the fix. "Found by" is the test that failed; it passes
once the fix is in.

Severity: **critical** (data loss, security hole, crash on start), **high**
(a main feature broken or wrong for everyone), **medium** (wrong in a
specific but ordinary situation), **low** (edge case or cosmetic).

Test defects found along the way (tests that leaked state, tautologies, wrong
fixtures) are not listed here; see `report.md`.

---

## Server — security and privacy

### BUG-001 — Rescanning a changed file unlocks, un-trashes and un-shares it (critical)
- **Requirement:** REQ-SCAN-007, REQ-LOCK-008
- **Found by:** `tests/integration/test_scan.py::test_changed_file_keeps_everything_the_user_did`
- **Reproduce:** lock (or trash, archive, share, edit) a photo; change the file's mtime (an external editor, a sync tool, `touch`); rescan. The photo is public again, back in the feed, its share link is gone and `edit_version` is 0.
- **Root cause:** `scan_once` writes changed files with `INSERT OR REPLACE`, which deletes the row and inserts a new one; only upload provenance and `added_at` were carried over by sub-selects. `private_to`, `trashed_at`, `archived`, `share_token` and `edit_version` were reset to their defaults.
- **Fix:** an upsert (`INSERT … ON CONFLICT(id) DO UPDATE`) that updates only the file-derived columns and leaves the user's state alone.
- **Status:** Fixed; the test named above passes.

### BUG-002 — Another admin can trash, restore, delete, album or tag your Locked items (critical)
- **Requirement:** REQ-LOCK-007
- **Found by:** `tests/security/test_locked_isolation.py::test_batch_routes_cannot_touch_someone_elses_locked_item`, `::test_other_routes_cannot_touch_it_either`
- **Reproduce:** admin A locks a photo. Admin B posts its id to `/api/media/batch_trash`, then `/api/media/batch_delete`: the file is deleted from disk. B can also add it to an album or tag it.
- **Root cause:** the per-item routes are guarded by the auth hook (`_visible_or_404`), but the batch routes, `POST /api/user_albums/<id>/items` and `POST /api/persons/<id>/tag/<mid>` take ids from the body or path and never check visibility.
- **Fix:** every batch route and both membership routes act only on items the caller can see.
- **Status:** Fixed; the test named above passes.

### BUG-003 — Stored XSS on the public share page (critical)
- **Requirement:** REQ-SHARE-004, REQ-SEC-002
- **Found by:** `tests/integration/test_share.py::test_share_page_escapes_the_file_name`
- **Reproduce:** a file named `x"><script>alert(1)</script>.jpg` (uploads keep the client's name) is shared; opening `/s/<token>` runs the script on the server's origin, where the session cookie lives (see BUG-004).
- **Root cause:** `share_view` interpolates the file name into `<title>` unescaped (the album page escapes, the item page did not).
- **Fix:** `html.escape` the name.
- **Status:** Fixed; the test named above passes.

### BUG-004 — The session cookie is readable from JavaScript (high)
- **Requirement:** REQ-AUTH-003
- **Found by:** `tests/security/test_sessions.py::test_session_cookie_flags`
- **Reproduce:** sign in on the web; `document.cookie` shows `chitra_session`.
- **Root cause:** `set_cookie` without `httponly=True`.
- **Fix:** `httponly=True` (the web app never reads the cookie).
- **Status:** Fixed; the test named above passes.

### BUG-005 — Session tokens accepted in the URL and written to the request log (high)
- **Requirement:** REQ-AUTH-009
- **Found by:** `tests/security/test_sessions.py::test_tokens_in_the_url_are_not_accepted`, `::test_request_log_never_contains_a_token`
- **Reproduce:** `GET /api/media?session=<token>` is signed in, and `server.log` records the full URL with the token.
- **Root cause:** `_session_token` falls back to `request.args["session"]`; no client uses it.
- **Fix:** tokens only from the `Authorization` header or the cookie.
- **Status:** Fixed; the test named above passes.

### BUG-006 — Changing a password leaves every other session signed in (medium)
- **Requirement:** REQ-AUTH-010
- **Found by:** `tests/security/test_sessions.py::test_password_change_ends_other_sessions`
- **Reproduce:** sign in on two devices; change the password on one; the other stays signed in.
- **Root cause:** `change_password` updates the hash only.
- **Fix:** delete the account's other sessions.
- **Status:** Fixed; the test named above passes.

### BUG-007 — Face groups show Locked photos to everyone (high)
- **Requirement:** REQ-LOCK-002
- **Found by:** `tests/security/test_locked_isolation.py::test_a_face_group_never_shows_a_locked_photo`
- **Reproduce:** lock the photo that is a face group's cover; every account still sees the face crop at `/api/clusters/<id>/thumb` and the locked item's id in `/api/clusters`.
- **Root cause:** the cluster list and cover route join `faces`/`media` without the visibility rule.
- **Fix:** covers come only from visible, non-trashed photos; the list reports the cover's media id only when visible.
- **Status:** Fixed; the test named above passes.

### BUG-008 — Signing out with an expired session fails; favicon asks for a login (low)
- **Requirement:** REQ-AUTH-007, REQ-AUTH-002
- **Found by:** `tests/security/test_sessions.py::test_logout_ends_the_session_everywhere_it_was_used`, `tests/security/test_auth_matrix.py::…[GET-/favicon.ico]`
- **Reproduce:** with an expired session, `POST /api/logout` answers 401 "login required" (the iOS app then shows the Locked-folder password sheet); `/favicon.ico` answers 401 on every page load once accounts exist.
- **Root cause:** neither path is in `_OPEN_PATHS`.
- **Fix:** both are open (logout is harmless without a session; the favicon is empty).
- **Status:** Fixed; the test named above passes.

## Server — data and behaviour

### BUG-009 — Editing a portrait phone photo turns it sideways (high)
- **Requirement:** REQ-EDIT-002
- **Found by:** `tests/integration/test_edit.py::test_edited_portrait_photo_stays_upright`
- **Reproduce:** edit (brightness, crop…) a photo stored landscape with EXIF Orientation 6 (most portrait phone photos): afterwards it displays rotated 90°.
- **Root cause:** `edit_media` applies `exif_transpose` to the pixels, then saves the original EXIF block, which still says "rotate 90°", so viewers rotate it again.
- **Fix:** reset the orientation tag in the EXIF that is written back.
- **Status:** Fixed; the test named above passes.

### BUG-010 — Two rotates at once lose a turn (medium)
- **Requirement:** REQ-EDIT-003
- **Found by:** `tests/edge/test_concurrency.py::test_double_tapped_rotate_turns_twice_and_never_corrupts`
- **Reproduce:** tap Rotate twice quickly: `edit_version` says 2 but the photo turned once.
- **Root cause:** read-modify-write of the file with no lock; both requests rotate the original.
- **Fix:** a per-item lock around edit and rotate.
- **Status:** Fixed; the test named above passes.

### BUG-011 — The same photo uploaded twice at once is stored twice, or fails with 500 (medium)
- **Requirement:** REQ-UPLOAD-004, REQ-UPLOAD-007
- **Found by:** `tests/edge/test_concurrency.py::test_the_same_photo_uploaded_twice_at_once_is_stored_once`
- **Reproduce:** two clients (phone backup and web) upload the same file at the same moment: both pass the duplicate check; if they arrive in the same millisecond they also share a staging name and one request crashes with `FileNotFoundError`.
- **Root cause:** the duplicate check and the insert are not atomic, and staging names are `<ms>-<name>`.
- **Fix:** unique staging names and one lock around check-and-store.
- **Status:** Fixed; the test named above passes.

### BUG-012 — A double-tapped favourite answers 500 (low)
- **Requirement:** REQ-FAV-001
- **Found by:** `tests/edge/test_concurrency.py::test_double_tapped_favourite_never_errors`
- **Root cause:** toggle is read-then-insert; two requests both insert and the second hits the primary key.
- **Fix:** toggle with a single conditional delete/insert that cannot conflict.
- **Status:** Fixed; the test named above passes.

### BUG-013 — Smart search fails on libraries with fewer embedded photos than asked for (high)
- **Requirement:** REQ-SEARCH-003
- **Found by:** `tests/integration/test_search_semantic.py::test_fewer_embedded_photos_than_top_k`
- **Reproduce:** a library with ≤ 80 CLIP-indexed photos (the phones ask for 200): every smart search answers 500 ("kth out of bounds"); the web silently falls back to filename search, iOS says "no CLIP index yet".
- **Root cause:** `np.argpartition(-sims, top_k)` requires `top_k < N`.
- **Fix:** clamp `top_k` to the number of embeddings.
- **Status:** Fixed; the test named above passes.

### BUG-014 — Smart search shows photos trashed after the index was loaded (medium)
- **Requirement:** REQ-SEARCH-004
- **Found by:** `tests/integration/test_search_semantic.py::test_items_trashed_after_loading_do_not_show`
- **Root cause:** trashed items are filtered only when the embedding matrix is loaded; the per-query hydration does not filter them.
- **Fix:** filter `trashed_at IS NULL` when hydrating results.
- **Status:** Fixed; the test named above passes.

### BUG-015 — Malformed input answers 500 on many routes (medium)
- **Requirement:** REQ-HTTP-002 (and REQ-FEED-002, REQ-MEM-005, REQ-SEARCH-002, REQ-MAP-002, REQ-EDIT-003, REQ-EDIT-004, REQ-PEOPLE-002)
- **Found by:** `tests/edge/test_malformed_input.py` (every route fuzzed), `tests/integration/test_feeds.py::test_non_numeric_paging_is_a_client_error`, `test_misc_routes.py::test_media_near_bad_coordinates_are_client_errors`, `test_edit.py::test_invalid_edit_is_a_client_error_and_leaves_the_file`, …
- **Reproduce:** `?page=abc`, `?days=x`, `?top_k=lots`, `/api/media_near` without coordinates, `?degrees=abc`, an edit with `"brightness": "bright"`, a JSON body that is a list or a number (login, unlock, albums, people, password…), a cluster name of `null`, `?page=10**20`, and every face-group route before the face indexer has run.
- **Root cause:** bare `int()`/`float()` on query parameters, `.get()` on whatever JSON arrived, unguarded PIL operations, SQLite integer overflow, and queries against tables that may not exist yet.
- **Fix:** shared helpers for integer/float parameters and object bodies that answer 400; edit input validated before the file is opened; missing face tables answer 404.
- **Status:** Fixed; the test named above passes.

### BUG-016 — HTTP Range: suffix ranges and 416 answers are wrong (medium)
- **Requirement:** REQ-VIDEO-001
- **Found by:** `tests/integration/test_video.py::test_suffix_range_is_the_last_n_bytes`, `::test_unsatisfiable_range_is_416_with_the_size`, `::test_unparseable_range_serves_the_whole_file`, `tests/edge/test_properties.py::test_range_responses_follow_rfc_7233`
- **Reproduce:** `Range: bytes=-100` returns the first 101 bytes (players that read an MP4's index from the end get garbage); a range past the end answers 416 without `Content-Range: bytes */size`; `Range: lines=1-2` answers 416 instead of the whole file.
- **Root cause:** `serve_with_range` treats an empty start as 0, and hands unknown units to werkzeug.
- **Fix:** RFC 7233 semantics for suffix and unsatisfiable ranges; unknown units ignored.
- **Status:** Fixed; the test named above passes.

### BUG-017 — Timeline counts trashed and archived items, in UTC months (medium)
- **Requirement:** REQ-TL-002
- **Found by:** `tests/integration/test_timeline_memories.py::test_timeline_counts_what_the_feed_shows`, `::test_timeline_months_agree_with_the_month_filter`
- **Reproduce:** trash a photo: the timeline still counts it. A photo taken 1 Jan 00:30 in India is counted under December (UTC) while `?year=2024&month=1` finds it in January.
- **Root cause:** the query filters only `private_to` and groups with `datetime(..., 'unixepoch')` (UTC).
- **Fix:** leave out trashed and archived items; group in local time.
- **Status:** Fixed. Uploads still count in the timeline (no client draws the timeline today; the Photos feed hides uploads).

### BUG-018 — Memories use the UTC day and include archived photos (medium)
- **Requirement:** REQ-MEM-002, REQ-MEM-003
- **Found by:** `tests/integration/test_timeline_memories.py::test_memories_use_the_local_day`, `::test_archived_items_are_not_memories`
- **Reproduce:** a photo taken at 03:00 in India on this day last year is not a memory (it is the previous day in UTC); an archived photo is.
- **Root cause:** "today" is local but each item's day is computed in UTC; no archive filter.
- **Fix:** both in local time; archived items excluded.
- **Status:** Fixed; the test named above passes.

### BUG-019 — Lists behind the phone viewers lack the state the viewer toggles (high)
- **Requirement:** REQ-FEED-007, REQ-AND-007, REQ-IOS-004
- **Found by:** `tests/integration/test_contracts.py::test_every_list_a_viewer_opens_carries_the_state_it_toggles`
- **Reproduce:** open a favourite photo from People or Memories on Android: the heart shows empty; tapping it un-favourites the photo. Archived photos show "Archive" and a tap un-archives them.
- **Root cause:** `/api/clusters/<id>/media`, `/api/persons/<id>/media`, `/api/memories` and `/api/user_albums/<id>/media` omit `favorite`, `archived` and/or `trashed_at` (persons also `ext`); the clients default them to 0.
- **Fix:** every list that feeds a viewer returns the same item fields as `/api/media`.
- **Status:** Fixed; the test named above passes.

### BUG-020 — Face groups and people include trashed photos (low)
- **Requirement:** REQ-PEOPLE-004
- **Found by:** `tests/integration/test_people.py::test_group_media_newest_first_without_locked_or_trashed`, `::test_person_media_leaves_out_trashed`
- **Fix:** filter `trashed_at IS NULL`.
- **Status:** Fixed; the test named above passes.

### BUG-021 — Permanent deletion leaves favourites, person tags and face rows behind (low)
- **Requirement:** REQ-TRASH-004
- **Found by:** `tests/integration/test_trash_archive_fav.py::test_permanent_delete_forgets_favourite_tags_and_faces`, `::test_purge_also_forgets_favourites`
- **Reproduce:** favourite, tag, then delete forever: rows remain; people counts include deleted photos; a new file at the same path would come back pre-favourited.
- **Fix:** one delete routine for manual delete and the 60-day purge that also removes favourites, person tags and faces (group counts and covers recomputed).
- **Status:** Fixed; the test named above passes.

### BUG-022 — An upload whose name starts with a dot disappears from the library on the next scan (low)
- **Requirement:** REQ-UPLOAD-008
- **Found by:** `tests/integration/test_upload.py::test_dot_named_upload_survives_a_rescan`
- **Root cause:** the upload is stored as `.name.jpg`; the scanner skips hidden files and prunes the row, orphaning the file.
- **Fix:** leading dots are stripped from uploaded names.
- **Status:** Fixed; the test named above passes.

### BUG-023 — Filename search: `%` and `_` are wildcards, a NUL matches everything, non-ASCII capitals are not folded (low)
- **Requirement:** REQ-FEED-005
- **Found by:** `tests/integration/test_feeds.py::test_search_wildcards_match_literally`, `tests/security/test_injection_and_escaping.py::…[q-\x00]`, `tests/edge/test_unicode_and_sizes.py::test_filename_search_is_case_insensitive_beyond_ascii`
- **Root cause:** `LIKE` without `ESCAPE`, and SQLite's `LOWER()` only folds ASCII.
- **Fix:** escaped pattern, NULs removed, Unicode case folding.
- **Status:** Fixed; the test named above passes.

### BUG-024 — A locked album can be given a (dead) share link (low)
- **Requirement:** REQ-SHARE-005
- **Found by:** `tests/integration/test_share.py::test_a_locked_album_cannot_be_shared`
- **Fix:** 403, like a locked item.
- **Status:** Fixed; the test named above passes.

### BUG-025 — A failed upload leaves a partial file in the hidden staging folder (low)
- **Requirement:** REQ-UPLOAD-007
- **Found by:** `tests/edge/test_failures_and_limits.py::test_a_failed_write_leaves_no_partial_file_or_row`
- **Fix:** the staging file is removed when the save fails.
- **Status:** Fixed; the test named above passes.

### BUG-026 — Early 401/404 answers carry no Server-Timing (low)
- **Requirement:** REQ-HTTP-001
- **Found by:** `tests/integration/test_misc_routes.py::test_server_timing_on_every_response[/api/media/…]`
- **Root cause:** the timer hook is registered after the auth hook, which can answer first.
- **Fix:** start the timer before any other hook.
- **Status:** Fixed; the test named above passes.

### BUG-027 — `FACE_DEVICE` with a provider name never matches (low)
- **Requirement:** REQ-GPU-003
- **Found by:** `tests/unit/test_gpu.py::test_onnx_face_device_override[env4-want4]`
- **Root cause:** the value is lower-cased before being compared with the case-sensitive provider list.
- **Fix:** case-insensitive match.
- **Status:** Fixed; the test named above passes.

### BUG-028 — Pinned dependencies with known vulnerabilities (high)
- **Requirement:** REQ-SEC-004
- **Found by:** `tools/security_scan.py` (pip-audit)
- **Reproduce:** `pip install -r server/requirements.txt` installs Pillow 10.4.0 (33 advisories, fixed in 12.3.0), Flask 3.0.3, pillow-heif 0.18.0 and python-dotenv 1.0.1, all with advisories.
- **Fix:** pins raised to fixed releases (the server already ran on Pillow 12.3.0 here); the full suite passes on them.
- **Status:** Fixed in `server/requirements.txt` (Flask 3.1.3, Pillow 12.3.0, pillow-heif 1.8.0, python-dotenv 1.2.3). The whole suite was run on those versions in a separate environment; `server/.venv` itself was not upgraded because the live server runs from it (see `report.md`).

### BUG-045 — A file changed on disk, or a new file at a deleted file's path, shows the old picture (high)
- **Requirement:** REQ-SCAN-007, REQ-THUMB-007
- **Found by:** mutation testing (`mutmut` runs each test twice in one process: `RenditionTests.test_sizes_snap_and_scale` then got the previous run's rotated thumbnail), then `tests/integration/test_scan.py::test_a_changed_file_gets_fresh_renditions_and_a_new_version`, `::test_a_new_file_at_a_deleted_path_never_shows_the_old_picture`
- **Reproduce:** edit a photo in another program (or let a sync tool replace it) and rescan: the grid and viewer keep the old thumbnail and preview, on the server and in every client cache. Delete `IMG_0001.jpg`, and later a new `IMG_0001.jpg` arrives at the same path (same id): it shows the deleted photo's thumbnail.
- **Root cause:** ids are derived from the path and renditions are cached by id; the scanner never invalidated renditions of changed, pruned or newly appearing files, and never bumped `edit_version`, the token clients put in immutable (one-year) thumbnail URLs. A re-created id restarted at `edit_version` 0, a URL the clients had already cached.
- **Fix:** the scanner drops the renditions of every changed, new and pruned file and bumps `edit_version` for changed ones; deleted and pruned ids leave their last version in a `retired_ids` table, and a new file taking such an id continues from it.
- **Status:** Fixed; the tests named above pass.

### BUG-046 — The first page load on a new install can fail with "database is locked" (medium)
- **Requirement:** REQ-HTTP-003
- **Found by:** Phase 5 random-order runs: `tests/edge/test_concurrency.py::test_double_tapped_rotate_turns_twice_and_never_corrupts` and `::test_double_tapped_favourite_never_errors` answered 500 about once in ten full runs; then `tests/edge/test_concurrency.py::test_the_first_requests_to_a_new_index_never_collide` and `tests/integration/test_workers.py::test_a_new_index_is_in_wal_mode_before_the_first_request`
- **Reproduce:** start the server on an empty `cache/` and open the web app: it sends several API calls at once. In a standalone experiment with two simultaneous first requests, one request in about forty failed with 500 `sqlite3.OperationalError: database is locked`.
- **Root cause:** `init_db()` creates the index in SQLite's default rollback-journal mode. Only the per-request `db()` switches it to WAL, so the first requests all try to make that switch at once. The switch upgrades a read lock to a write lock, and SQLite does not wait (no busy timeout) for that upgrade, so the losers fail at once. Once one switch has succeeded, WAL mode is stored in the file and the race cannot happen again. So it only affects a new index, which every test library is.
- **Fix:** `init_db()` sets WAL mode when it creates or upgrades the index, before the server starts answering or scanning.
- **Status:** Fixed; the tests named above pass.

### BUG-050 — A file with a line break (or other control character) in its name cannot be opened (low)
- **Requirement:** REQ-VIDEO-001
- **Found by:** Phase 6 exploratory testing (odd file names), then `tests/integration/test_odd_files.py::test_a_name_with_control_characters_is_served`
- **Reproduce:** a file named `new⏎line.jpg` (possible on Linux and macOS, e.g. from a sync tool) shows in the grid, but "open original", download and its public share link answer 500.
- **Root cause:** `send_file` puts the file name into the `Content-Disposition` header, and header values may not contain line breaks.
- **Fix:** originals are sent with a download name whose control characters are replaced.
- **Status:** Fixed; the test named above passes.

### BUG-051 — A damaged photo opened as JPEG, or a damaged shared HEIC, answers 500 (low)
- **Requirement:** REQ-VIDEO-005, REQ-HTTP-002
- **Found by:** Phase 6 exploratory testing (empty, truncated and mislabelled files), then `tests/integration/test_odd_files.py::test_a_damaged_photo_asked_as_jpeg_is_refused_not_a_crash`
- **Reproduce:** an empty or truncated `.heic` (an interrupted copy): "open original" in the viewer (`/full?as=jpeg`), or its public share link, shows "Internal Server Error".
- **Root cause:** the JPEG conversion turns any decoding failure into `abort(500)`; the share routes do not catch it at all.
- **Fix:** a file that cannot be decoded answers 422 with a message saying the file may be damaged.
- **Status:** Fixed; the test named above passes.

### BUG-052 — A link inside the library can publish any file on the server (medium)
- **Requirement:** REQ-SEC-001
- **Found by:** Phase 6 exploratory testing (a symbolic link named `link-to-etc.jpg` pointing at `/etc/hostname` was indexed and `/full` returned the file), then `tests/integration/test_odd_files.py::test_a_link_out_of_the_library_is_never_indexed_or_served`, `::test_a_file_swapped_for_a_link_out_of_the_library_is_not_served`
- **Reproduce:** anyone who can write to the library folder (a shared or synced folder) adds `ln -s ~/.ssh/id_rsa key.jpg`; after a scan every account can download it, and a share link publishes it.
- **Root cause:** the scanner indexes symbolic links like files, and the routes that serve originals open the path without checking where it leads.
- **Fix:** the scanner skips links that lead out of the library (links inside it still work), and the original-file routes refuse a path that resolves outside the library.
- **Status:** Fixed; the tests named above pass.

### BUG-053 — A deeply nested JSON body answers 500 on any route (low)
- **Requirement:** REQ-HTTP-002
- **Found by:** Phase 6 exploratory testing (oversized and odd bodies), then `tests/edge/test_malformed_input.py::test_deeply_nested_json_is_refused_not_a_crash`
- **Reproduce:** `curl -X POST /api/login -H 'Content-Type: application/json' --data "$(printf '[%.0s' {1..10000})$(printf ']%.0s' {1..10000})"`: 500 and a traceback in the log. The login route needs no session, so anyone on the network can trigger it.
- **Root cause:** Flask's `get_json(silent=True)` only swallows `ValueError`; Python's JSON decoder raises `RecursionError` for deep nesting.
- **Fix:** `_json_obj()`, which every JSON route uses, answers 400 for it.
- **Status:** Fixed; the test named above passes.

### BUG-059 — iPhone videos are dated hours off: their local capture time is read as UTC (medium)
- **Requirement:** REQ-META-008
- **Found by:** Phase 5 review of surviving mutants (no test read the iPhone QuickTime keys), then `tests/integration/test_metadata.py::test_iphone_clip_keys_date_place_and_camera`
- **Reproduce:** an iPhone clip shot at 10:00 in India carries `com.apple.quicktime.creationdate = 2024-06-15T10:00:00+0530`. It is stored as 10:00 UTC (15:30 in India), 5 h 30 min late: clips shot after 18:30 land on the next day in the timeline and in "On this day", and sort after photos taken later. Everywhere else the error is the local UTC offset.
- **Root cause:** `_video_meta` prefers the Apple key (local time plus offset) over `creation_time` (UTC) but parses both as UTC, ignoring the offset.
- **Fix:** the offset, when present, is applied; `Z` or no offset still means UTC (`creation_time`).
- **Status:** Fixed; the test named above passes.

## Web app

### BUG-029 — "Select all" in an album or in search results selects the whole library (critical)
- **Requirement:** REQ-WEB-005
- **Found by:** `tests/e2e/test_web_selection_albums.py::test_select_all_inside_an_album_selects_only_the_album`, `::test_select_all_in_search_results_selects_only_the_results`
- **Reproduce:** open an album with 2 photos (or search "beach"), select one, press Select all: every photo in the library is selected. "Move to trash" then trashes the library.
- **Root cause:** `selectAll()` pages through `/api/media` with the view's parameters; album and search views have none that `/api/media` understands, so it returns everything.
- **Fix:** views whose items are all loaded (album, search, people) select from what is shown.
- **Status:** Fixed; the test named above passes.

### BUG-030 — Clicking "Account" in the sidebar breaks the photo grid (high)
- **Requirement:** REQ-WEB-002, REQ-WEB-009
- **Found by:** `tests/e2e/test_web_accounts_locked.py::test_first_run_creates_the_admin_then_asks_to_sign_in`
- **Reproduce:** click Account, close it: the grid says "Failed to load (TypeError…)"; after the very first sign-in the grid stays empty.
- **Root cause:** the Account entry sits in `#nav` without a `data-view`; the generic click handler calls `switchView(undefined)`.
- **Fix:** only entries with a view switch views.
- **Status:** Fixed; the test named above passes.

### BUG-031 — Albums and accounts whose names contain quotes cannot be renamed or deleted (medium)
- **Requirement:** REQ-WEB-006, REQ-SEC-002
- **Found by:** `tests/e2e/test_web_selection_albums.py::test_album_names_with_quotes_can_be_renamed[…Amma's 60th…]`, `tests/e2e/test_web_accounts_locked.py::test_admin_manages_users_including_names_with_quotes`
- **Reproduce:** an album called "Amma's 60th": Rename does nothing (a syntax error in the console). The same for deleting the user "O'Brien".
- **Root cause:** names are put inside inline `onclick="…('name')"` handlers; `&#39;` is decoded by the HTML parser before the JavaScript runs.
- **Fix:** the handlers are attached in code with the name passed as data.
- **Status:** Fixed; the test named above passes.

### BUG-032 — The Locked folder shows only its first 80 items (medium)
- **Requirement:** REQ-WEB-010
- **Found by:** `tests/e2e/test_web_accounts_locked.py::test_locked_folder_pages_through_everything`
- **Root cause:** the infinite-scroll observer's view list omits `locked`.
- **Fix:** include it.
- **Status:** Fixed; the test named above passes.

### BUG-033 — The tag popup does not show the people already tagged (low)
- **Requirement:** REQ-WEB-011
- **Found by:** `tests/e2e/test_web_people_search.py::test_person_tag_popup_shows_existing_tags`
- **Reproduce:** tag a photo "Ravi", reload, open Tag people: no check mark; tapping Ravi tags it again instead of untagging.
- **Root cause:** tags are remembered only in the page's memory; the server never reports them.
- **Fix:** `GET /api/media/<id>` returns the photo's people; the popup reads them.
- **Status:** Fixed; the test named above passes.

### BUG-034 — HEIC files the browser cannot type are refused (medium)
- **Requirement:** REQ-WEB-008
- **Found by:** `tests/e2e/test_web_upload_share.py::test_heic_is_accepted_even_when_the_browser_gives_it_no_type`
- **Reproduce:** on Windows or Linux (no HEIC MIME mapping) drop an iPhone `.HEIC`: "No image/video files".
- **Root cause:** the upload filter trusts `File.type` only.
- **Fix:** accept by extension too.
- **Status:** Fixed; the test named above passes.

### BUG-035 — Accessibility: unlabelled images, low contrast, no keyboard access to photos (medium)
- **Requirement:** REQ-WEB-013
- **Found by:** `tests/a11y/test_axe_views.py`, `tests/a11y/test_axe_smoke.py`
- **Reproduce:** axe-core reports `image-alt` (critical: album and camera covers), `color-contrast` (serious: the blue buttons, sidebar headings), `scrollable-region-focusable` (serious); a keyboard user cannot reach or open a photo.
- **Fix:** alt text on every image, darker accent and lighter labels, photo tiles focusable and opened with Enter/Space.
- **Status:** Fixed; the test named above passes.

### BUG-047 — A slow answer for a screen the user already left is painted into the current one (medium)
- **Requirement:** REQ-WEB-014
- **Found by:** Phase 6 exploratory testing (a slow connection, simulated per endpoint), then `tests/e2e/test_web_late_answers.py`
- **Reproduce:** on a slow connection:
  - open an album and switch to Photos before it has loaded: the album's photos are added to the Photos grid, and the album's bar ("Rename", "Share", "Delete album") appears above Photos and still works on the album;
  - type `s`, then `sunset`, in Search: the results of both queries are shown together under the count for one of them;
  - search, then open Videos before the results arrive: the photo results appear among the videos;
  - open a person, then Favorites: the person's photos replace Favorites;
  - open People, then Photos: Photos says "No people yet. Run the face indexer".
  - type in Search and switch to Videos within a third of a second: the search still runs when the typing pause ends, and replaces the Videos grid with its results.
- **Root cause:** only the paged grid (`loadGrid`) checks that the view has not changed while its request was in flight; the album, people, devices, person/face-group and search loaders paint whatever arrives, whenever it arrives, and the search debounce timer fires whatever view is open by then.
- **Fix:** every loader takes the view generation before its request and drops the answer if the user has moved on since (a new search counts as moving on); the typing pause only starts a search while Search is still open.
- **Status:** Fixed; the tests named above pass.

### BUG-048 — A signed-out tab asks for the Locked-folder password instead of signing in (medium)
- **Requirement:** REQ-WEB-009
- **Found by:** Phase 6 exploratory testing (two tabs, two accounts), then `tests/e2e/test_web_sessions.py::test_a_session_ended_elsewhere_asks_to_sign_in_again`, `::test_a_deleted_member_is_asked_to_sign_in`
- **Reproduce:** sign in in two tabs; change the password in one. In the other, open any view: the "Locked folder — enter your password" box opens. The new password is refused ("Wrong password") because the session is gone; only a reload gets to the sign-in box. A member whose account an admin deletes gets the same Locked-folder box, although members have no Locked folder.
- **Root cause:** `api()` treats every 401 while the page believes someone is signed in as "the Locked folder wants the password again", without checking whether the session still exists.
- **Fix:** on a 401 the page re-reads `/api/auth/state`; a lost session opens the sign-in box, and only a live session asks for the Locked-folder password.
- **Status:** Fixed; the tests named above pass.

### BUG-049 — Actions on an item that has just gone fail silently (low)
- **Requirement:** REQ-WEB-015
- **Found by:** Phase 6 exploratory testing, then `tests/e2e/test_web_sessions.py::test_acting_on_an_item_that_just_went_says_so`
- **Reproduce:** open a photo in the viewer; meanwhile an admin moves it to their Locked folder (or deletes it). Tap ★ or ⓘ: nothing happens, no message; the browser console shows an uncaught error.
- **Root cause:** viewer actions call `getJSON`, which throws on a non-OK answer, and nothing catches it.
- **Fix:** failed requests that nothing else handles are reported in a toast; a 404 says the item is no longer available, closes the viewer and reloads the view.
- **Status:** Fixed; the test named above passes.

### BUG-054 — A double-tapped ★ can show "favourite" when it is not (low)
- **Requirement:** REQ-WEB-004, REQ-WEB-014
- **Found by:** Phase 6 exploratory testing (impatient user on a slow connection), then `tests/e2e/test_web_late_answers.py::test_a_double_tapped_star_ends_as_the_server_says`, `::test_a_star_answer_lands_on_its_own_photo`
- **Reproduce:** in the viewer tap ★ twice quickly on a connection where the first answer is slower than the second: the server toggles twice (not a favourite) but the star stays lit, because the first, older answer lands last. Tapping ★ and stepping to the next photo before the answer arrives lights the next photo's star (and can mark the wrong tile).
- **Root cause:** `toggleFav` sends a toggle per tap and paints whichever answer arrives last onto whatever is on screen by then.
- **Fix:** a tap while the previous toggle for the item is still in flight is ignored, so a double tap is one toggle; the answer updates its own item and tile, and the viewer's star only if that item is still on screen.
- **Status:** Fixed; the test named above passes.

### BUG-055 — On a phone-sized browser the viewer's Trash button is off the screen (low)
- **Requirement:** REQ-WEB-004
- **Found by:** Phase 6 exploratory testing (390 × 844 touch viewport), then `tests/e2e/test_web_viewer.py::test_every_viewer_action_is_on_screen_on_a_phone`
- **Reproduce:** open the web app on a phone (or a narrow window) and open a photo: the toolbar runs past the right edge; 🗑 (and for admins also ＠) cannot be reached.
- **Root cause:** the toolbar is a single flex row that never wraps; the page has no narrow-screen rules.
- **Fix:** the toolbar wraps onto a second row when it does not fit.
- **Status:** Fixed; the test named above passes.

## Android

### BUG-036 — A server address typed without `http://` crashes the app on every start (critical)
- **Requirement:** REQ-AND-030
- **Found by:** `android/e2e/e2e.py` "address without http:// does not crash the app", `GalleryViewModelTest.startsWithAStoredAddressThatHasNoScheme`
- **Reproduce:** Settings → server `192.168.1.5:8000`: the app crashes, and crashes again on every launch until its data is cleared (which also wipes the backup ledger).
- **Root cause:** the address is stored first, then Retrofit throws `IllegalArgumentException` for a URL without a scheme inside the ViewModel's start-up coroutine.
- **Fix:** addresses are normalised (`http://` added) before they are stored and when read; an address that is still invalid shows an error instead of crashing.
- **Status:** Fixed: `api/ServerUrl.kt` normalises addresses; Settings stores and returns only normalised ones; the ViewModel refuses the rest with a message.

### BUG-037 — The Photos feed or search can spin forever (high)
- **Requirement:** REQ-AND-002
- **Found by:** `GalleryViewModelTest.changingFilterDuringALoadStillLoads`
- **Reproduce:** type two characters into Search quickly, or open Videos and go back before the first page arrives: the spinner never stops until a full refresh.
- **Root cause:** `setFilter`/`setQuery`/`setSemantic` start a new generation but keep `loading = true`; `loadNext()` then returns early, and the stale request exits without clearing the flag.
- **Fix:** a reset clears `loading`, so the new list always loads.
- **Status:** Fixed; the test named above passes.

### BUG-038 — The photo editor never saves, and never shows the photo (high)
- **Requirement:** REQ-AND-010
- **Found by:** `ContractDecodingTest.item_actions`, `android/e2e/e2e.py` "editor loads the photo it edits"
- **Reproduce:** open a photo, Edit: the preview is blank; Apply or Auto-enhance closes the editor without changing anything.
- **Root cause:** (1) `PhotoApi.edit` takes `Map<String, JsonElement>`, which Kotlin compiles to a wildcard type Retrofit refuses to build, so every call throws (and the error is swallowed); (2) the preview URL is `Urls.full(...) + "&v=…"`, i.e. `/full&v=0` without a `?`, a 404.
- **Fix:** `@JvmSuppressWildcards` on the parameter; the preview URL built with the right separator.
- **Status:** Fixed; the test named above passes.

### BUG-039 — Rescan from the app always fails (low)
- **Requirement:** REQ-SCAN-001
- **Found by:** `ContractDecodingTest.rescan_response_decodes`
- **Root cause:** `rescan()` expects `Map<String, String>`; the server answers `{"ok": true, "scan": {…}}`.
- **Fix:** decode as a JSON object.
- **Status:** Fixed; the test named above passes.

### BUG-040 — Backed-up photos lose their location (high)
- **Requirement:** REQ-AND-034
- **Found by:** `android/e2e/e2e.py` "backed-up photo keeps its location"
- **Reproduce:** a GPS-tagged photo from the camera roll arrives on the server without coordinates; the Map stays empty for phone backups. Its content hash also differs from an unstripped copy, so de-duplication against the original fails.
- **Root cause:** since Android 10 MediaStore redacts location from the bytes it hands out unless the app holds `ACCESS_MEDIA_LOCATION` and asks for the original.
- **Fix:** request `ACCESS_MEDIA_LOCATION` and open originals (`MediaStore.setRequireOriginal`) for hashing and upload.
- **Status:** Fixed: `ACCESS_MEDIA_LOCATION` requested with the photo permission; `data/Originals.kt` opens originals for the size, the hash and the upload. The permission callback now decides on the photo permission only (granting notifications alone used to switch backup on).

### BUG-041 — A file the server refuses is re-sent on every backup run (medium)
- **Requirement:** REQ-AND-035
- **Found by:** `android/e2e/e2e.py` "refused file is not re-sent every run"
- **Reproduce:** a RAW `.dng` in the camera folder: every run uploads it again (and five such files at the top of the roll stop every run).
- **Root cause:** only accepted uploads are written to the ledger.
- **Fix:** a permanent refusal (unsupported type, too large) is recorded in the ledger too.
- **Status:** Fixed; the test named above passes.

### BUG-042 — Debug launch hooks are open to every app on the phone (high)
- **Requirement:** REQ-AND-040
- **Found by:** inspection of the distributed APK (`aapt dump badging`: `application-debuggable`), `DebugHooks.kt`
- **Reproduce:** the APKs served from `server/static/` are debug builds; any installed app can start `MainActivity` with `--es server_url …`, redirecting the backup (and the bearer token) to its own server.
- **Root cause:** the hooks are gated only on the debuggable flag, and the launcher activity is exported.
- **Fix:** the hooks are compiled in only for the E2E build (`-Pe2eHooks`), which `e2e.py` builds; ordinary debug builds ignore the extras.
- **Status:** Fixed: hooks compiled in only with `-Pe2eHooks=true` (a generated boolean resource), which `e2e.py` and `make test-all` use. Rebuild and redistribute the APK to take the fix to phones.

### BUG-056 — Rotating the phone in the Locked folder puts the locked photos on the Photos screen (high)
- **Requirement:** REQ-AND-012
- **Found by:** Phase 6 exploratory testing on the emulator (it was on the suspected list from code review), then the `android/e2e/e2e.py` steps "rotation keeps the current screen" and "rotation never shows locked photos on Photos"
- **Reproduce:** Collections → Locked folder → password; rotate the phone. The app jumps to the Photos tab, which now lists the locked photos, outside the Locked view (no idle relock, nothing hides them when the phone is handed over). Rotating back leaves them there. More generally any rotation, fold or dark-mode switch returns to the Photos tab.
- **Root cause:** the activity is recreated on every configuration change; the current tab and screen live in `remember` state and are lost, while the `GalleryViewModel` survives with its filter still set to Locked, so the home grid shows the locked list.
- **Fix:** `MainActivity` handles rotation, size, fold and dark-mode changes itself (`android:configChanges`), so Compose re-lays out the same screen instead of recreating the activity.
- **Status:** Fixed; the steps named above pass on the emulator.

### BUG-057 — The sign-in token is sent to any server address typed in Settings (high)
- **Requirement:** REQ-AND-025
- **Found by:** Phase 6 exploratory testing on the emulator (suspected from code review): after changing the address to a second server, all 5 of its requests carried the first server's `Authorization: Bearer` token; then `api/AuthHeaderTest.kt::tokenIsNotSentToAnotherServer` and the `e2e.py` step "a new server address never receives the old token"
- **Reproduce:** sign in; Settings → type another address (a typo, or a machine someone else controls) → Save. That server receives a valid session for the real one and can use it to read, lock, share or delete the library.
- **Root cause:** `Auth.interceptor` adds the token to every request of every client, whatever the host; changing the address keeps the session.
- **Fix:** the token is stored with the address it was issued by; the interceptor sends it only to that origin, and saving a different address signs out.
- **Status:** Fixed; the tests named above pass.

### BUG-058 — With an expired session, Collections silently shows no albums (medium)
- **Requirement:** REQ-AND-021
- **Found by:** Phase 6 exploratory testing on the emulator (suspected from code review): after the password was changed on another device, Collections listed no albums and asked nothing; only opening Favorites showed the sign-in box; then the `e2e.py` step "an expired session on Collections asks to sign in"
- **Reproduce:** sign in on the phone; change the password elsewhere (or an admin signs the phone out); open Collections: the album and people rows are empty, as if the library had none.
- **Root cause:** the Collections screen loads albums and face groups with `runCatching { … }.getOrDefault(empty)`, so a 401 becomes an empty list.
- **Fix:** a 401 there raises the same sign-in prompt as the main feed.
- **Status:** Fixed; the step named above passes on the emulator.

### BUG-061 — On a phone, admins cannot reach Trash, Archive or Close in the viewer (high)
- **Requirement:** REQ-AND-006, REQ-AND-043
- **Found by:** reported by the owner ("admin, not seeing the delete button"); reproduced on the emulator (1080 px wide, signed in as admin): the viewer's buttons end at Rotate, cut off; Archive, Trash and Close lie past the right edge. Then the `e2e.py` step "every viewer action is on screen in portrait".
- **Reproduce:** sign in as an admin on a phone in portrait, open a photo: the delete (trash) button is not there. Members see fewer buttons, so for them it fits.
- **Root cause:** all eleven actions sit in one row (11 × 48 dp ≈ 530 dp) on a screen about 400 dp wide; the row does not wrap or scroll.
- **Fix:** the viewer has a top bar (Close; Info, Favourite, Share) and a bottom bar for the item actions (album, move, lock, edit, rotate, archive or restore, trash), both kept inside the safe screen area.
- **Status:** Fixed in Android 0.20; the step named above passes on the emulator. Checked on the owner's Galaxy Z Fold6 as an admin: all 11 actions on screen on the cover and the inner screen, upright and sideways.

### BUG-062 — After rotating or unfolding with a photo open, the viewer no longer covers the screen (medium)
- **Requirement:** REQ-AND-012, REQ-AND-043
- **Found by:** reported by the owner ("when the phone rotates the pictures do not align"); reproduced on the emulator: in landscape a strip of the Photos screen shows beside the viewer and the buttons sit over the photo. Then the `e2e.py` step "the viewer fills the screen after rotating".
- **Reproduce:** open a photo, rotate the phone (or unfold a foldable).
- **Root cause:** the viewer was a Compose dialog window. A dialog window keeps the size it opened with and stays inside the app's frame; since BUG-056's fix the activity is no longer recreated on rotation, so after turning the phone the dialog kept its old size and position. Making the dialog window edge to edge and resizing it on configuration changes was tried and did not help: Android 11+ still sized it inside the system bars and the cutout.
- **Fix:** the viewer is now a full-screen layer in the app's own window, so it always has exactly the app's size; Back closes it, it takes every touch meant for the screen beneath, and its controls sit inside the safe drawing area.
- **Status:** Fixed in Android 0.20; the step named above passes on the emulator. Checked on the owner's Galaxy Z Fold6: cover screen and unfolded inner screen, upright and sideways, the photo centred and whole.

## Found while merging the two lines of work

### BUG-063 — A disk or folder that is briefly away unlocks and un-trashes its photos (critical)
- **Requirement:** REQ-SCAN-014, REQ-SCAN-015, REQ-LOCK-008
- **Found by:** review of the merged code; then `tests/integration/test_state_survives.py::test_an_upload_while_the_disk_is_away_does_not_unlock_or_untrash_anything`
- **Reproduce:** lock a photo; let its folder become unreadable, or unmount the disk and upload one photo; scan; bring the folder back; scan. The locked photo is public.
- **Root cause:** pruning deleted the rows of files it did not see, with the user's state; the guard for an empty library only worked when no file at all was seen, and `os.walk` hides folders it cannot read.
- **Fix:** folders and files that cannot be read are not pruned; a pruned item's state is kept in `absent_media` and restored with the row when the same file returns. A second review of the fix found that a restored trash date let the next purge delete the file at once, and five ways for a lock to get lost (hash backfill while away, unreadable on return, album locked meanwhile, two photos from one path, changed while away); each has its own test in the same file.
- **Status:** Fixed.

### BUG-064 — Moving or deleting a photo while it is being edited leaves a stray copy (high)
- **Requirement:** REQ-EDIT-006
- **Found by:** review of the merged code; then `tests/integration/test_state_survives.py::test_moving_a_photo_while_it_is_being_edited`
- **Reproduce:** start an edit, and move or permanently delete the same photo before it is saved. The edit writes the file back at the old path, where the next scan indexes it as a new, unlocked photo.
- **Root cause:** edits took `_edit_lock`; move, organise and deletion did not.
- **Fix:** they take it too. Lock order: scan, edit, upload.
- **Status:** Fixed.

### BUG-065 — The automatic purge can delete a photo that was just restored (high)
- **Requirement:** REQ-TRASH-003
- **Found by:** review of the merged code; then `tests/integration/test_state_survives.py::test_a_photo_restored_while_the_trash_empties_itself_is_kept`
- **Reproduce:** restore a photo from the Trash while the daily purge is running.
- **Root cause:** the purge listed the photos once and deleted them without looking again.
- **Fix:** `_delete_trashed` checks each photo again inside the write transaction that deletes it.
- **Status:** Fixed.

### BUG-066 — The web editor keeps a locked photo on screen after the folder closes (high)
- **Requirement:** REQ-WEB-010, REQ-LOCK-004
- **Found by:** review of the merged code; then `tests/e2e/test_web_accounts_locked.py::test_the_editor_does_not_keep_a_locked_photo_on_screen`
- **Reproduce:** open a locked photo in the editor and wait a minute, or press Back.
- **Root cause:** closing the viewer did not close the editor above it.
- **Fix:** `closeViewer` closes the editor, which also drops its picture.
- **Status:** Fixed.

### BUG-067 — A photo moved into an album folder that is a link out of the library disappears (medium)
- **Requirement:** REQ-SEC-001, REQ-ORG-002
- **Found by:** review of the merged code; then `tests/integration/test_state_survives.py::test_a_photo_is_never_moved_through_a_link_out_of_the_library`
- **Reproduce:** make an album folder a symlink to a folder elsewhere; move a photo to it.
- **Root cause:** the destination was not checked.
- **Fix:** `_inside_library`, for move, organise and upload.
- **Status:** Fixed.

### BUG-068 — Smaller privacy and clean-up defects (low)
- **Requirement:** REQ-LOCK-010, REQ-SHARE-006, REQ-TRASH-004, REQ-UPLOAD-001
- **Found by:** review of the merged code; then `tests/integration/test_state_survives.py::test_locked_pictures_are_never_left_in_a_browser_cache` and the tests after it, `test_a_very_long_file_name_uploads`
- **Reproduce:** see the tests.
- **Root cause:** pictures of locked items were cacheable for a year; share tokens were in the request log; permanent deletion left the `face_state` row, so a later photo with that id was never searched for faces; the staging name made names over 218 bytes too long.
- **Fix:** no-store, masked log paths, the row is deleted, a short staging name.
- **Status:** Fixed.

### BUG-071 — Moving a photo onto the path of a vanished one fails, and a locked photo becomes public (high)
- **Requirement:** REQ-ORG-001, REQ-ORG-002, REQ-LOCK-008
- **Found by:** review of the merged code; then `tests/integration/test_state_survives.py::test_a_locked_photo_moved_onto_a_vanished_photos_path_stays_locked`
- **Reproduce:** delete a photo on disk without a rescan; move a locked photo of the same name into that album. The move answers 500; the next scan lists the locked photo as a new, public one.
- **Root cause:** the file was renamed first; recording it then failed on the old row's path, and the rollback did not move the file back.
- **Fix:** `_claim_path` sets the old row aside, and `_relocate` moves and records one item at a time, or does neither. Uploads and saved copies claim their path the same way, so a scan cannot index them halfway (an upload could answer 500, a copy could land in the Trash).
- **Status:** Fixed.

### BUG-072 — A move that overlaps "organise uploads" or a scan can mix up or drop a photo (medium)
- **Requirement:** REQ-ORG-001, REQ-SCAN-008, REQ-LOCK-008
- **Found by:** review of the merged code; then `test_organising_uses_the_library_as_it_is_once_it_may_start` and `test_a_photo_moved_away_and_back_during_a_scan_stays_indexed` in `tests/integration/test_state_survives.py`
- **Reproduce:** start organise while a move runs, and upload a photo to the freed path: the moved photo's id, and its lock, end up on the new file. Or move a photo away and back during a scan: it is gone from the app until the next scan.
- **Root cause:** organise read its list before it had the locks; the scan pruned from what the walk saw without another look at the disk.
- **Fix:** organise reads the list under the locks; the prune keeps a row whose file is there.
- **Status:** Fixed.

### BUG-070 — A scan stops with "UNIQUE constraint failed" when a new photo is moved while it runs (low)
- **Requirement:** REQ-SCAN-009, REQ-ORG-002
- **Found by:** review of the merged code; then `tests/integration/test_state_survives.py::test_a_photo_indexed_and_moved_while_a_scan_runs_does_not_stop_the_scan`
- **Reproduce:** while a scan runs, upload a photo and move it to another album at once.
- **Root cause:** the scan chose an id when it saw the file, and wrote it up to 200 files later.
- **Fix:** ids are given when the rows are written, inside the write transaction.
- **Status:** Fixed.

### BUG-069 — An app on the default server address asks to sign in again after the update (medium)
- **Requirement:** REQ-AND-025, REQ-IOS-015
- **Found by:** review of the merged code; then `SessionOriginTest.kt::anOldSessionOnTheDefaultAddressIsKept` and `AuthTests.swift::testAnOldSessionOnTheDefaultAddressIsStillSent`
- **Reproduce:** sign in with an older version without ever changing the server address; update.
- **Root cause:** the session's origin fell back to the saved address, and an address that was never changed is not saved.
- **Fix:** the last fallback is the default address.
- **Status:** Fixed. The Android test and the iOS logic check pass; the XCTest was not run.

## iOS (verified on Linux; confirm on a Mac)

### BUG-043 — Content hash of a `Data` slice is wrong (low)
- **Requirement:** REQ-HASH-001
- **Found by:** `ios/ChitraTests/HashVectorsTests.swift::testSlicesHashLikeCopies`
- **Root cause:** `ContentHash.of(_:)` subscripts with absolute indices; a slice keeps its parent's indices.
- **Fix:** offsets from `startIndex`.
- **Status:** Fixed; verified by the Linux XCTest run. Confirm with `xcodebuild test` on a Mac.

### BUG-044 — One malformed row empties a whole page (medium)
- **Requirement:** REQ-IOS-016
- **Found by:** `ios/ChitraTests/ContractTests.swift::testOneBadRowDoesNotEmptyThePage`
- **Root cause:** `MediaPage` decodes `items` with a fallback of `[]` for the whole array.
- **Fix:** items decode one by one; a bad row is dropped, the rest shown.
- **Status:** Fixed; verified by the Linux XCTest run. Confirm with `xcodebuild test` on a Mac.

### BUG-060 — The sign-in token is sent to any server address (iOS twin of BUG-057) (high)
- **Requirement:** REQ-IOS-015
- **Found by:** Phase 6, after BUG-057 on Android: `ios/ChitraTests/AuthTests.swift::testTheTokenGoesOnlyToTheServerThatIssuedIt` (Linux XCTest run) showed `Auth.apply` adding `Bearer <token>` to a request for an unrelated host; `Settings.setServerURL` keeps the session when the address changes.
- **Reproduce:** sign in; Settings → another address → every request to it carries the first server's session.
- **Root cause:** as on Android: `Auth.apply(to:)` and `Auth.headers()` add the token whatever the host.
- **Fix:** `Auth` records the address that issued the token (sessions saved before this belong to the address configured then) and attaches it only to that scheme, host and port; saving a different address drops the session; the video player asks for the header for its own URL.
- **Status:** Fixed; the Linux XCTest run passes. Build and run on a Mac to confirm (`AuthSession`, `Settings` and `ViewerView` are not compiled on Linux).

---

## Suspected, not reproduced here

Found by reading code (the Android and iOS reviews); not fixed, because the
rules only allow fixing what a test has confirmed. Each needs a device or a
Mac to reproduce. They are on the human checklist.

**Android**
- The Albums and People "See all" screens show the raw error text (e.g. HTTP 401) instead of the sign-in prompt when the session has ended (REQ-AND-021; the Collections tab is fixed, BUG-058); the backup worker retries a 401 forever (REQ-AND-037).
- Viewers opened from Map and Memories offer Trash/Archive/Restore that do nothing (REQ-AND-008).
- The Locked-folder idle timer is off while a viewer is open; Back does not relock; no FLAG_SECURE in Recents (REQ-AND-023).
- `canDelete` defaults to true until `/api/auth/state` answers, so members briefly see delete controls (REQ-AND-022).

Confirmed and fixed in Phase 6, so no longer here: rotation leaking the Locked folder (BUG-056), the token sent to a new address (BUG-057, iOS BUG-060), the empty Collections tab on an ended session (BUG-058). Checked and not a bug: the map with photos at ±89.9° latitude (the e2e step "the map survives photos at the poles").

**iOS**
- The Library viewer's binding creates a new `UUID()` on every read, so a state change closes and reopens the viewer (REQ-IOS-002).
- Transcoded videos (4K, > 16 Mbit/s, non-mp4) likely do not play in AVPlayer: `stream.mp4` has no length or ranges (REQ-IOS-003).
- Every 401 while signed in opens the Locked-folder password sheet (REQ-IOS-006).
- Wi-Fi-only is bypassed by the "manual" runs that switching backup on starts (REQ-IOS-012).
- Background backup has no expiration handler (REQ-IOS-014).
- `path.removeLast()` after an album action can trap when the user already left (REQ-IOS-009).
- The editor preview is cached by a counter that restarts at 0 (REQ-IOS-010).
- Signed-out users see Trash and Rescan (REQ-IOS-007).
