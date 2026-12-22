# Chitra for macOS (`ChitraMac`)

Native macOS SwiftUI client for Chitra that syncs photos & videos from your Mac to your self-hosted Chitra server and safely frees up local space for backed-up items.

## Features
- **Two sync sources**:
  - **Apple Photos Library** (entire library or selected albums via `PhotoKit`)
  - **Local Mac Folders** (add any folder like `~/Pictures`, Desktop, or external drives)
- **Zero-waste deduplication**: Checks files 200 at a time against `POST /api/upload/check` using Chitra's exact `quick_hash` (SHA-256 of size + first 256 KiB + last 64 KiB) so already-backed-up items are never re-uploaded.
- **Safe Free Up Space**:
  - Lists backed-up items still taking space on your Mac with total reclaimable size.
  - **Re-verifies every selected file against the server by content hash before deleting** — refuses to delete anything the server no longer confirms.
  - Keeps Live Photos, edited photos, RAW pairs and shared-album items, whose full content sync does not upload.
  - Keeps anything that changed while it was being checked.
  - Never trashes `~/Pictures`, other standard folders, or a folder holding a Photos library: only their verified files.
  - Apple Photos items move to Photos **Recently Deleted**; local folder files move to **macOS Trash**.
- **Menu Bar Extra**: Shows live sync progress, one-click **Sync Now**, and **Open Chitra in Browser**.
- **Library Browser & Auth**: Browse/search your server library, Keychain-backed session tokens, and automatic periodic sync.

## Build & Run
```bash
cd macos
xcodegen generate
xcodebuild -project ChitraMac.xcodeproj -scheme ChitraMac -configuration Debug CODE_SIGNING_ALLOWED=NO build
open build/Debug/ChitraMac.app
```

## Run Unit Tests
```bash
cd macos
xcodebuild test -project ChitraMac.xcodeproj -scheme ChitraMac CODE_SIGNING_ALLOWED=NO
```
