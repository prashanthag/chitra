# Chitra — Improvements & Roadmap

## Completed
- **Non-Destructive Photo Editor (Server + Web + Android + iOS)**:
  - Automatic original backup (`cache/originals/`) + `POST /api/media/<id>/revert`.
  - `save_copy: true`, `warmth`, `vignette`, `rotate`, clamped `crop`, and local AI `portrait_blur` (`rembg`).
  - Fullscreen Web Editor with live CSS preview, drag-to-crop presets, and Hold-to-Compare.
  - Live client-side preview (`ColorMatrix` on Android, SwiftUI modifiers on iOS) + Warmth + Save Copy + Revert.
- **Native macOS Sync & Space-Cleanup Client (`macos/`, `ChitraMac`)**:
  - Syncs Apple Photos Library (`PhotoKit`) and Local Mac Folders (`NSOpenPanel`) with 3-layer content-hash deduplication.
  - Safe **Free Up Space** (per-file and **Delete Backed-Up Folder**) with mandatory server re-verification by content hash before moving to macOS Trash / Photos Recently Deleted.
  - Batched duplicate checks (200 files/request), per-file transfer progress and local thumbnails.
  - Menu Bar Extra, Server Library browser, Keychain auth, and periodic auto-sync.

## Planned Backlog
- **ChitraMac**:
  - Upload every part of Live Photos, edited photos and RAW pairs, so that they can be deleted locally.
- **Local GPU AI Editor (5070)**:
  - Local Magic Eraser / object removal (LaMa / IOPaint) and AI photo upscale / face restoration (Real-ESRGAN / CodeFormer).
- **Library tools**:
  - Near-duplicate / burst photo finder using existing CLIP embeddings + `content_hash`.
- **Hardening**:
  - Rate limiting & session TTL on `/api/login` and `/api/locked/unlock`, `lru_cache` for `_place_for`, and single-query `list_user_albums()`.
