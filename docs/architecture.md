# Chitra — Architecture Overview

## Components
- **`server/`**: Flask + Waitress media server (`app.py`), single-file Web UI (`static/index.html`), and optional GPU/ML CLI workers (`clip_indexer.py`, `face_indexer.py`, `recluster.py`, `gps_backfill.py`, `prewarm_thumbs.py`).
- **`android/`**: Kotlin + Jetpack Compose client (`com.buildapp.photos`), Retrofit/OkHttp, WorkManager background backup, Room/SQLite upload ledger, ExoPlayer video, OSMDroid Places map.
- **`ios/`**: SwiftUI iOS 17+ client (`com.buildapp.photos`), XcodeGen (`ios/project.yml`), Keychain auth, `BGProcessingTask` backup, SQLite upload ledger, AVFoundation video player.
- **`macos/`**: SwiftUI macOS 14+ desktop sync client (`com.buildapp.photos.mac`, `ChitraMac`), XcodeGen (`macos/project.yml`), Menu Bar Extra, PhotoKit + Local Folder sync, SQLite `SyncLedger`, server-verified Free Up Space & Safe Folder Trash.

## Shared Data & Protocol Contracts
- **Database (`cache/index.db`)**: SQLite (WAL mode, `busy_timeout=30000`). Core tables: `media`, `favorites`, `albums`, `album_media`, `users`, `sessions`, `persons`, `person_media`, `scan_state`, plus ML tables `faces`, `clusters`, `face_state`, and `media.clip_embedding`.
- **Content Hashing (`quick_hash`)**: SHA-256 of the 8-byte big-endian size + first 256 KiB + last 64 KiB (non-overlapping), implemented identically across Python (`server/app.py`), Kotlin (`android/.../ContentHash.kt`), iOS (`ios/.../ContentHash.swift`), and macOS (`macos/.../ContentHash.swift`).
- **Upload & Dedup Flow**:
  1. Client checks local SQLite ledger.
  2. Client calls `POST /api/upload/check` with `[{name, size, hash}]` (matches by `content_hash` across any name/folder, fallback `name + size`).
  3. Client streams un-backed-up files via multipart `POST /api/upload` (`device`, `device_make`, `folder`, `file`); server files into `<Camera>/<YYYY>/<MM-Mon>/` or `uploads/YYYY-MM-DD/`.
- **Non-Destructive Photo Editing**:
  - First in-place edit/rotate snapshots the original into `cache/originals/<id><ext>`.
  - `POST /api/media/<id>/edit` supports `brightness`, `contrast`, `saturation`, `sharpness`, `warmth`, `vignette`, `portrait_blur` (`rembg`), `rotate`, `crop`, `auto_enhance`, and `save_copy`.
  - `POST /api/media/<id>/revert` atomically restores the untouched original and bumps `edit_version`.
- **Video Playback**:
  - `GET /api/media/<id>/play?codecs=...` redirects (302) to `/full` (HTTP Range direct play) or `/stream.mp4` (live fragmented H.264 transcode via NVENC/CPU).
