#!/bin/bash
# Runs the iOS app's platform-independent logic and its XCTests on Linux, in
# the official Swift Docker image: URL building, JSON models (including the
# contract fixtures recorded from the real server), the content hash, the
# backup planner, gallery sectioning and the auth header.
#
# The sources are copied from ios/Chitra unchanged except for three
# mechanical adaptations, so nothing here can drift from the app:
#   * FoundationNetworking is imported where Linux keeps URLRequest;
#   * DeviceMedia.swift contributes only its two plain-data types and the
#     pure defaultAlbumIds (the rest is PhotoKit);
#   * PhotoAPI.swift contributes only its JSONValue enum;
#   * Theme.swift contributes only its label functions (Palette is SwiftUI;
#     relativeLabel needs RelativeDateTimeFormatter, missing on Linux).
# If one of those files changes shape the build fails loudly here.
#
# The same tests run on a Mac with `xcodebuild test` (see ios/README.md).
set -euo pipefail
cd "$(dirname "$0")/.."                       # ios/
pkg=Tools/LinuxTests
rm -rf "$pkg/Sources" "$pkg/Tests"
mkdir -p "$pkg/Sources/Chitra" "$pkg/Tests/ChitraTests"

net='#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
'
for f in Chitra/API/Urls.swift Chitra/API/Models.swift Chitra/Data/Auth.swift \
         Chitra/Data/ContentHash.swift Chitra/Data/BackupPlanner.swift \
         Chitra/UI/GallerySections.swift Chitra/UI/GalleryState.swift; do
  { printf '%s' "$net"; cat "$f"; } > "$pkg/Sources/Chitra/$(basename "$f")"
done
awk '/^enum DeviceMedia/{exit} {print}' Chitra/Data/DeviceMedia.swift \
  | grep -v '^import Photos' > "$pkg/Sources/Chitra/DeviceTypes.swift"
# …plus its one pure function (the planner's default album choice).
{ echo 'enum DeviceMedia {'
  awk '/static func defaultAlbumIds/{on=1} on{print} on&&/^    }$/{exit}' Chitra/Data/DeviceMedia.swift
  echo '}'; } >> "$pkg/Sources/Chitra/DeviceTypes.swift"
grep -q 'struct DeviceItem' "$pkg/Sources/Chitra/DeviceTypes.swift" \
  && grep -q 'func defaultAlbumIds' "$pkg/Sources/Chitra/DeviceTypes.swift" \
  || { echo "DeviceMedia.swift changed shape"; exit 2; }
# relativeLabel needs RelativeDateTimeFormatter, which Linux Foundation lacks.
awk 'BEGIN{skip=0} /^enum Palette/||/^func relativeLabel/{skip=1} skip&&/^}/{skip=0; next} !skip' Chitra/UI/Theme.swift \
  | grep -v '^import SwiftUI' | { printf 'import Foundation\n'; cat; } > "$pkg/Sources/Chitra/Labels.swift"
grep -q 'func monthLabel' "$pkg/Sources/Chitra/Labels.swift" || { echo "Theme.swift changed shape"; exit 2; }
# PhotoAPI.swift: only its JSONValue enum (the networking half needs the UI).
awk '/^enum JSONValue/{on=1} on{print}' Chitra/API/PhotoAPI.swift \
  | { printf 'import Foundation\n'; cat; } > "$pkg/Sources/Chitra/JSONValue.swift"
grep -q 'enum JSONValue' "$pkg/Sources/Chitra/JSONValue.swift" || { echo "PhotoAPI.swift changed shape"; exit 2; }
for f in ChitraTests/*.swift; do
  { printf '%s' "$net"; cat "$f"; } > "$pkg/Tests/ChitraTests/$(basename "$f")"
done

repo="$(cd .. && pwd)"
docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp \
  -e CONTRACTS_DIR=/repo/contracts \
  -v "$repo":/repo -w "/repo/ios/$pkg" swift:6.1-noble \
  swift test --parallel --xunit-output .build/xunit.xml
