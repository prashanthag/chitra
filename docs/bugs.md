# Chitra — Bugs & Fixes Log

## Fixed
- **Stored XSS & non-`HttpOnly` cookie (`server/app.py`, `server/static/index.html`)**: Unescaped filename in `/s/<token>` and inline `onclick` interpolation in album rename & user delete allowed JS injection; fixed with `escape()`, CSP headers, `httponly=True`, and `addEventListener`.
- **Rescan wiping locked/trash/edit metadata (`server/app.py`)**: `scan_once()` used `INSERT OR REPLACE INTO media`, resetting `private_to`, `trashed_at`, `archived`, `edit_version`, and `clip_embedding` on `mtime` changes; replaced with `ON CONFLICT(path) DO UPDATE SET ...` and `try/finally` lock cleanup.
- **Locked-folder / IDOR bypasses (`server/app.py`)**: Added `private_to` / `session_unlocked()` guards to `batch_trash`, `batch_restore`, `batch_delete`, `user_albums` delete/share/items, and `cluster_thumb`.
- **EXIF double-rotation & non-atomic overwrites (`server/app.py`)**: `edit_media()` and `rotate_media()` now transpose first, reset EXIF orientation `0x0112 = 1`, and save via temp file + `os.replace()`.
- **HTTP suffix byte ranges & ffmpeg deadlock (`server/app.py`)**: Fixed `Range: bytes=-N` parsing + 416 `Content-Range`, and switched `media_stream_mp4()` `stderr` from `PIPE` to `TemporaryFile()` with `proc.wait()`.
- **CLIP startup race & small-index crash (`server/app.py`)**: Published `_clip_state["embs"]` last in `_load_clip_index_locked()` and guarded `np.argpartition` when `top_k >= len(sims)`.
- **Face bbox scale mismatch (`server/face_indexer.py`)**: Scaled detected bboxes from `MAX_EDGE=1280` back to full-resolution coordinates so `cluster_thumb` and `media_passport` crop accurately.
- **Web UI state & video bugs (`server/static/index.html`)**: Fixed "Select All" selecting entire library in `ualbum`/`search`, `#navAccount` click crash, missing `'locked'` infinite scroll, `state.uploading` unset, password dialog autofill, leaked `<video>` connections on swipe/close, and audio-only HEVC playback (`videoWidth === 0` fallback to `/stream.mp4`).
- **Android bugs**: Fixed `EditorScreen` `/full&v=0` 404, `ViewerDialog` share path traversal & missing Auth header, `GalleryViewModel` spinner deadlock & unvalidated `serverUrl` crash & token leak on server switch, `PhotoApi` OkHttpClient pool leak & `rescan()` return type, `SettingsScreen` Android 13+ permission check, `AlbumsScreen` duplicate-key pagination, `BackupWorker` swallowed `CancellationException`, and disabled `allowBackup`.
- **iOS bugs**: Migrated `Auth.token` to Keychain + cookie cleanup, removed `NSAllowsArbitraryLoads`, cleared `ImageLoader` caches on logout/relock, fixed `VideoPage` zombie `AVPlayer` & double `/play` retry, shared `PhotoAPI.defaultSession`, fixed `LibraryView` `fullScreenCover` `UUID()` recreation, serialized `BGProcessingTask` + added `beginBackgroundTask` expiration handler + fail-closed `NetworkMonitor`, fixed `Uploader` `FileHandle.write(contentsOf:)`, sanitized `ShareSheet` filenames, and fixed `PhotoMapView` video extension.

## ChitraMac: local deletion (found and fixed 2026-12-21; tests in `macos/ChitraMacTests/DeleteFlowTests.swift`)
- **MAC-1 Every delete refused as "not confirmed on server"**: `macos/.../ContentHash.swift` hashed a 1 MiB head and no size; the server, Android and iOS hash the 8-byte big-endian size + 256 KiB head + 64 KiB tail. No Mac hash could ever match. The unit test compared the Mac hash with itself.
- **MAC-2 Delete trusted the hash saved at sync time**: a file changed after sync would have been verified by its old content. The file on disk is now hashed at the moment of deletion.
- **MAC-3 "Delete Folder" on `~/Pictures` cannot work and must not**: macOS denies deleting it (`group:everyone deny delete`), and it holds `Photos Library.photoslibrary`, which the folder scan skipped without counting. Such folders are now kept and only their verified files are trashed.
- **MAC-4 Folder check ignored files it did not verify**: videos when "Include videos" is off, files under 1 KiB. They would have gone to Trash unchecked.
- **MAC-5 Network and sign-in errors were shown as "not confirmed on server"**.
- **MAC-6 One undeletable Photos item failed the whole Photos batch**, and items not found were recorded as deleted. Shared-album items are now refused (deleting one removes it for everyone in the album).
- **MAC-7 Photos items with data that sync does not upload** (Live Photo video, edits, RAW pair) counted as backed up. They are now kept.
- **MAC-8 A restored or replaced file at a previously synced path was never synced again.**
- **MAC-9 Trash errors were dropped**, so the user saw only "N failed". `trashItem` can also report success after only copying an item (seen on the read-only system volume), so the original is now checked to be gone.

## ChitraMac: sync and deletion, second pass (2026-12-21; from an independent review, tests in the same file)
- **MAC-10 One server request per file before uploading**: files are now checked 200 per request (Photos exports: up to 1 GiB per batch). A second copy inside a batch is not sent again. When the server cannot answer the check, sync stops with the reason instead of uploading everything.
- **MAC-11 No progress for big videos, no previews**: bytes sent are shown per file, and Free Up Space shows thumbnails. Uploads may take up to 24 h (was 30 min); a stalled one still fails after 5 min. Copying a file into the upload body no longer keeps it all in memory.
- **MAC-12 Stopping a sync counted the current file as failed** and reported the sync as finished.
- **MAC-13 Delete Folder could trash files nobody checked**: files added during the check, and hidden files. The folder is now listed again right before trashing and must be identical; a folder with hidden photos stays.
- **MAC-14 A file changed between its check and its deletion was trashed**: inode, size, mtime and ctime (for Photos items the modification date) must be the same as when it was read.
- **MAC-15 Items the server does not have stayed "backed up" for ever**, as did files rewritten at the same size. A failed check now drops the ledger row, and the modification time is recorded and compared. Rows from older versions are re-checked once.
- **MAC-16 Sync said "Up to date" when it had skipped a source** (no Photos access, missing folder, unreadable items) or was signed out. It now says what was not backed up.
- **MAC-17 A check overlapping a delete could block sync and delete until relaunch.**
- **MAC-18 RAW, TIFF, AVIF and MTS files were uploaded on every sync and refused every time.** They are no longer sent, are reported as not backed up, and keep their folder from being trashed.
- **MAC-19 Five files that always fail blocked all files after them**: they now go last in the next sync.
- **MAC-20 Changing the server address during a delete checked the files on the new server** (no test).
- **MAC-21 A failed Photos export left a partial temp file** (no test). Bursts are no longer deleted, since only one of their photos is synced.
- **MAC-22 The app stayed "Offline", with Sync Now disabled, after the server came back**: its state was read only at launch, at sign-in or -out and by the refresh button, so an app opened during a server restart looked offline for days while its hourly sync worked. A sync now updates it and says so when the server does not answer, the app checks again when it comes to the front and every 30 seconds while its window is open, and Sync Now always works. A check that is cancelled (window closed, Stop pressed) no longer counts as "Offline". The 30-second check and the button itself have no test.
- **MAC-23 No way to add a folder where its folders are listed**: Free Up Space > Local Folders had no Add Folder button, and picking a folder already in the list did nothing without saying so. Both pages now have the button and say what happened.
- The default server address was `192.168.68.86`, which does not answer; it is now `192.168.68.74`.

## Server, web, Android and iOS (2026-12-21, from an independent review; server tests: `ReusedPathTests`)
- **SRV-1 Rescan failed for good once a path was reused**: a photo keeps its id when it moves, so a new file at its old path got an id already in use. Such a file now gets another id (`free_id`).
- **SRV-2 Revert could overwrite a photo with a different, older one**: backups in `cache/originals` were matched by id only. `media.edited_hash` now ties a backup to the file our last edit wrote; any other backup is moved to `cache/originals/stale`, never used. Purging the trash removes the backup, and keeps items whose file is missing (disk not mounted) or could not be deleted. Edits, rotations and reverts run one at a time.
- **SRV-3 "Save as Copy" could replace the index row of an earlier copy** that had been moved.
- **SRV-4 A scan while the photo disk was not mounted dropped every favorite, people tag, lock and album.** A scan that finds no files at all no longer prunes, and favorites and people tags survive a prune.
- **SRV-5 A person's cover kept showing a photo after it was locked** (cached crop). The cache is now per face.
- **SRV-6 Web crop cut the wrong area** on portrait phone photos. The crop is sent as fractions (`crop_norm`); a rotated photo must be saved before cropping.
- **SRV-7 Editing or rotating a portrait phone photo saved it lying on its side**: the orientation was reset before it was applied.
- **Web**: restore and trash report the number of items really changed.
- **iOS**: a relocked Locked folder signed the user out; an expiring background task did not stop the running backup; the first automatic backup after launch could be skipped; the Keychain migration dropped the token when the write failed; every launch cleared the thumbnail cache on a server without accounts; the default port was 8001 (the recovery server).
- **Android and iOS editor**: showed an old picture after Revert or on reopening; Android did not refresh the gallery after Revert.

## Known / Remaining
- Editing or rotating changes the stored content hash, so a reinstalled phone or the Mac app no longer finds the unedited original on the server and sends it again.
- Backups in `cache/originals/stale` are never cleaned up, not even when their photo is deleted for ever.
- Photos edited or rotated by the version before SRV-7 may lie on their side; Revert restores them.
- RAW (`.cr2`, `.dng`, `.nef`, `.arw`...), TIFF, AVIF and MTS files are not backed up at all: the server refuses these types (`PHOTO_EXTS`/`VIDEO_EXTS` in `server/app.py`). The Photos library holds 34 `.cr2` files (1.27 GB).
- Verifying or syncing a Photos item stored only in iCloud downloads it. Stop waits for the export in progress.
- ChitraMac uploads one resource per Photos item, so Live Photos, edited photos and RAW pairs are never deletable (MAC-7) until sync uploads all parts.
- `/api/upload/check` answers from the index only: it does not check that the file is still on the server's disk, and it matches by name + size when a row has no hash yet.
- ChitraMac's Library view shows server photos (first 120) but cannot open or delete them.
- The `5070` entry in the Mac's `~/.ssh/config` still points to `192.168.68.86`; the server is at `192.168.68.74`.
- No rate limiting on `/api/login` and `/api/locked/unlock`; server sessions have no TTL expiry.
- `server/app.py` `list_user_albums()` uses per-album queries (N+1) and `_place_cache` is unbounded.
- `5070` exhibited intermittent Wi-Fi latency spikes / SSH timeouts during testing.
