import Foundation
import Photos
import UniformTypeIdentifiers

struct MacAlbum: Identifiable, Hashable {
    let id: String
    let title: String
    let count: Int
}

struct LocalMediaCandidate: Identifiable {
    let sourceKey: String      // "photos:<localId>" or "file:<path>"
    let sourceKind: String     // "photos" | "folder"
    let fileName: String
    let folderName: String
    let mediaKind: String      // "photo" | "video"
    let mime: String
    let size: Int64
    let fileURL: URL?          // non-nil for local folder items
    let asset: PHAsset?        // non-nil for Apple Photos items

    var id: String { sourceKey }
}

enum MacMediaSources {
    static let photoExts: Set<String> = [
        "jpg", "jpeg", "png", "webp", "gif", "bmp",
        "heic", "heif",
    ]
    static let videoExts: Set<String> = [
        "mp4", "mov", "m4v", "mkv", "avi", "webm", "3gp",
    ]
    /// Camera formats macOS may not recognise as photos or videos.
    private static let otherMediaExts: Set<String> = [
        "tif", "tiff", "avif", "dng", "cr2", "cr3", "nef", "nrw", "arw", "raf", "orf", "rw2", "pef", "srw", "x3f",
        "mts", "m2ts", "mpg", "mpeg", "wmv", "flv", "insv", "insp", "360", "lrv", "braw", "r3d",
    ]

    /// A photo or video the server does not accept (photoExts and videoExts
    /// are the server's PHOTO_EXTS and VIDEO_EXTS).
    static func isUnsupportedMedia(_ ext: String) -> Bool {
        if photoExts.contains(ext) || videoExts.contains(ext) { return false }
        if otherMediaExts.contains(ext) { return true }
        guard let type = UTType(filenameExtension: ext) else { return false }
        return type.conforms(to: .image) || type.conforms(to: .movie)
    }

    static func photosAuthStatus() -> PHAuthorizationStatus {
        PHPhotoLibrary.authorizationStatus(for: .readWrite)
    }

    static func hasPhotosAccess() -> Bool {
        let s = photosAuthStatus()
        return s == .authorized || s == .limited
    }

    static func requestPhotosAccess() async -> Bool {
        let status = await PHPhotoLibrary.requestAuthorization(for: .readWrite)
        return status == .authorized || status == .limited
    }

    static func listPhotosAlbums() -> [MacAlbum] {
        guard hasPhotosAccess() else { return [] }
        var out: [MacAlbum] = []
        let userAlbums = PHAssetCollection.fetchAssetCollections(with: .album, subtype: .any, options: nil)
        userAlbums.enumerateObjects { col, _, _ in
            let assets = PHAsset.fetchAssets(in: col, options: nil)
            if assets.count > 0 {
                out.append(MacAlbum(id: col.localIdentifier, title: col.localizedTitle ?? "Album", count: assets.count))
            }
        }
        return out.sorted { $0.title.localizedCaseInsensitiveCompare($1.title) == .orderedAscending }
    }

    /// Scans Apple Photos Library (all items or selected albums).
    static func scanPhotosLibrary(albumIds: Set<String>, includeVideos: Bool) -> [LocalMediaCandidate] {
        guard hasPhotosAccess() else { return [] }
        let opts = PHFetchOptions()
        opts.sortDescriptors = [NSSortDescriptor(key: "creationDate", ascending: false)]
        if !includeVideos {
            opts.predicate = NSPredicate(format: "mediaType == %d", PHAssetMediaType.image.rawValue)
        } else {
            opts.predicate = NSPredicate(
                format: "mediaType == %d OR mediaType == %d",
                PHAssetMediaType.image.rawValue,
                PHAssetMediaType.video.rawValue
            )
        }

        var seen: Set<String> = []
        var result: [LocalMediaCandidate] = []

        func appendAssets(_ fetch: PHFetchResult<PHAsset>, folderName: String) {
            fetch.enumerateObjects { asset, _, _ in
                let key = "photos:\(asset.localIdentifier)"
                guard !seen.contains(key) else { return }
                seen.insert(key)
                let info = primaryResourceInfo(for: asset)
                let kind = asset.mediaType == .video ? "video" : "photo"
                result.append(LocalMediaCandidate(
                    sourceKey: key,
                    sourceKind: "photos",
                    fileName: info.name,
                    folderName: folderName,
                    mediaKind: kind,
                    mime: info.mime,
                    size: info.size,
                    fileURL: nil,
                    asset: asset
                ))
            }
        }

        if albumIds.isEmpty {
            appendAssets(PHAsset.fetchAssets(with: opts), folderName: "Apple Photos")
        } else {
            let cols = PHAssetCollection.fetchAssetCollections(withLocalIdentifiers: Array(albumIds), options: nil)
            cols.enumerateObjects { col, _, _ in
                appendAssets(PHAsset.fetchAssets(in: col, options: opts), folderName: col.localizedTitle ?? "Apple Photos")
            }
        }
        return result
    }

    /// Recursively scans user-selected local Mac folders.
    /// `problems` says what was left out, so that a sync that missed something
    /// is not reported as complete.
    static func scanFolders(_ folders: [String], includeVideos: Bool) -> (items: [LocalMediaCandidate], problems: [String]) {
        let fm = FileManager.default
        var problems: [String] = []
        var unsupported = 0
        var result: [LocalMediaCandidate] = []
        var seen: Set<String> = []

        for folderPath in folders {
            let rootURL = URL(fileURLWithPath: folderPath, isDirectory: true)
            let rootName = rootURL.lastPathComponent
            var unreadable = 0
            defer { if unreadable > 0 { problems.append("\(unreadable) item(s) in \"\(rootName)\" could not be read") } }
            guard fm.fileExists(atPath: folderPath), let enumerator = fm.enumerator(
                at: rootURL,
                includingPropertiesForKeys: [.isRegularFileKey, .fileSizeKey],
                options: [.skipsHiddenFiles, .skipsPackageDescendants],
                errorHandler: { _, _ in unreadable += 1; return true }
            ) else {
                problems.append("folder \"\(rootName)\" is not there")
                continue
            }

            for case let fileURL as URL in enumerator {
                guard let vals = try? fileURL.resourceValues(forKeys: [.isRegularFileKey, .fileSizeKey]),
                      vals.isRegularFile == true
                else { continue }
                let ext = fileURL.pathExtension.lowercased()
                let isPhoto = photoExts.contains(ext)
                let isVideo = videoExts.contains(ext)
                let size = Int64(vals.fileSize ?? 0)
                if size >= 1024 && isUnsupportedMedia(ext) { unsupported += 1 }
                guard isPhoto || (includeVideos && isVideo) else { continue }
                if size < 1024 { continue } // skip tiny junk files
                let canonical = fileURL.standardizedFileURL.path
                let key = "file:\(canonical)"
                guard !seen.contains(key) else { continue }
                seen.insert(key)

                let mime = UTType(filenameExtension: ext)?.preferredMIMEType
                    ?? (isVideo ? "video/mp4" : "image/jpeg")
                result.append(LocalMediaCandidate(
                    sourceKey: key,
                    sourceKind: "folder",
                    fileName: fileURL.lastPathComponent,
                    folderName: rootName,
                    mediaKind: isVideo ? "video" : "photo",
                    mime: mime,
                    size: size,
                    fileURL: fileURL,
                    asset: nil
                ))
            }
        }
        if unsupported > 0 { problems.append(unsupportedText(unsupported)) }
        return (result, problems)
    }

    static func unsupportedText(_ n: Int) -> String {
        "\(n) photo(s) or video(s) in formats the server does not accept (such as RAW and TIFF)"
    }

    private static func primaryResource(for asset: PHAsset) -> PHAssetResource? {
        let resources = PHAssetResource.assetResources(for: asset)
        let preferred: [PHAssetResourceType] = asset.mediaType == .video
            ? [.video, .fullSizeVideo]
            : [.photo, .fullSizePhoto]
        return resources.first { preferred.contains($0.type) } ?? resources.first
    }

    private static func primaryResourceInfo(for asset: PHAsset) -> (name: String, mime: String, size: Int64) {
        guard let res = primaryResource(for: asset) else {
            let ext = asset.mediaType == .video ? "mov" : "jpg"
            return ("\(asset.localIdentifier.prefix(12)).\(ext)", asset.mediaType == .video ? "video/quicktime" : "image/jpeg", 0)
        }
        let name = res.originalFilename
        let ext = (name as NSString).pathExtension.lowercased()
        let mime = UTType(filenameExtension: ext)?.preferredMIMEType
            ?? (asset.mediaType == .video ? "video/quicktime" : "image/jpeg")
        var size: Int64 = 0
        if res.responds(to: NSSelectorFromString("fileSize")),
           let num = res.value(forKey: "fileSize") as? NSNumber {
            size = num.int64Value
        }
        return (name, mime, size)
    }

    /// Exports a PHAsset's primary resource to a temporary file URL (caller must remove).
    static func exportAssetToTempFile(_ asset: PHAsset) async throws -> URL {
        guard let res = primaryResource(for: asset) else {
            throw NSError(domain: "ChitraMac", code: 1, userInfo: [NSLocalizedDescriptionKey: "No asset resource"])
        }
        let ext = (res.originalFilename as NSString).pathExtension
        let tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("chitra-ph-\(UUID().uuidString).\(ext.isEmpty ? "bin" : ext)")
        let opts = PHAssetResourceRequestOptions()
        opts.isNetworkAccessAllowed = true
        do {
            try await withCheckedThrowingContinuation { (cont: CheckedContinuation<Void, Error>) in
                PHAssetResourceManager.default().writeData(for: res, toFile: tmp, options: opts) { err in
                    if let err { cont.resume(throwing: err) }
                    else { cont.resume() }
                }
            }
        } catch {
            try? FileManager.default.removeItem(at: tmp) // it may be half written
            throw error
        }
        return tmp
    }

    /// Hash and size of a Photos item's original as it is now, without a temp copy.
    static func hashAsset(localIdentifier: String) async throws -> (hash: String, size: Int64, modified: Date?) {
        guard let asset = PHAsset.fetchAssets(withLocalIdentifiers: [localIdentifier], options: nil).firstObject,
              let res = primaryResource(for: asset)
        else { throw CocoaError(.fileNoSuchFile) }
        let opts = PHAssetResourceRequestOptions()
        opts.isNetworkAccessAllowed = true
        final class Box: @unchecked Sendable { var hash = ContentHash.Streaming() }
        let box = Box()
        let modified = asset.modificationDate // before reading, so a later edit shows
        let hashed: (hash: String, size: Int64) = try await withCheckedThrowingContinuation { cont in
            // PhotoKit delivers the chunks in order, then calls completion.
            PHAssetResourceManager.default().requestData(for: res, options: opts) { chunk in
                box.hash.append(chunk)
            } completionHandler: { err in
                if let err { cont.resume(throwing: err) }
                else { cont.resume(returning: box.hash.finalize()) }
            }
        }
        return (hashed.hash, hashed.size, modified)
    }

    /// The records whose local copy is still on this Mac.
    static func existingLocally(_ records: [BackedUpRecord]) -> [BackedUpRecord] {
        let ids = records.compactMap(\.photosLocalIdentifier)
        var present: Set<String> = []
        if !ids.isEmpty && hasPhotosAccess() {
            PHAsset.fetchAssets(withLocalIdentifiers: ids, options: nil).enumerateObjects { asset, _, _ in
                present.insert(asset.localIdentifier)
            }
        }
        return records.filter { record in
            if let path = record.localFilePath { return FileManager.default.fileExists(atPath: path) }
            if let id = record.photosLocalIdentifier { return present.contains(id) }
            return false
        }
    }

    /// Sync uploads one resource per item. Anything else the item holds exists
    /// only on this Mac, so deleting the item would lose it.
    static func unsyncedParts(_ types: [PHAssetResourceType]) -> String? {
        if types.contains(.pairedVideo) || types.contains(.fullSizePairedVideo) { return "Live Photo video is not on the server" }
        if types.contains(.alternatePhoto) { return "RAW/JPEG pair is not fully on the server" }
        let hasOriginal = types.contains(.photo) || types.contains(.video)
        if hasOriginal && (types.contains(.fullSizePhoto) || types.contains(.fullSizeVideo)) {
            return "edited version is not on the server"
        }
        return nil
    }

    private static func deleteBlocker(for asset: PHAsset) -> String? {
        if asset.sourceType.contains(.typeCloudShared) {
            return "in a shared album (deleting would remove it for everyone)"
        }
        if asset.representsBurst { return "a burst, and only one of its photos is on the server" }
        if !asset.canPerform(.delete) { return "Photos does not allow deleting it" }
        return unsyncedParts(PHAssetResource.assetResources(for: asset).map(\.type))
    }

    /// Moves Photos items to "Recently Deleted". Items that cannot be deleted
    /// are left out, because one of them would fail the whole request.
    /// `verified` maps each item to its modification date when it was checked.
    static func deletePhotosAssets(verified: [String: Date?]) async throws -> (deleted: Set<String>, blocked: [String: String]) {
        var deletable: [PHAsset] = []
        var blocked: [String: String] = [:]
        let localIdentifiers = Array(verified.keys)
        PHAsset.fetchAssets(withLocalIdentifiers: localIdentifiers, options: nil).enumerateObjects { asset, _, _ in
            if verified[asset.localIdentifier] != .some(asset.modificationDate) {
                blocked[asset.localIdentifier] = changedReason
            } else if let reason = deleteBlocker(for: asset) { blocked[asset.localIdentifier] = reason }
            else { deletable.append(asset) }
        }
        let found = Set(deletable.map(\.localIdentifier))
        for id in localIdentifiers where !found.contains(id) && blocked[id] == nil {
            blocked[id] = "not found in Apple Photos"
        }
        if !deletable.isEmpty {
            let assets = deletable
            try await PHPhotoLibrary.shared().performChanges {
                PHAssetChangeRequest.deleteAssets(assets as NSArray)
            }
        }
        return (found, blocked)
    }

    static let changedReason = "changed while it was being checked"

    /// Moves files to macOS Trash (recoverable), except any that is no longer
    /// in the state it was verified in.
    static func trashLocalFiles(_ verified: [String: FileStamp]) -> (deletedPaths: [String], failed: [String: String]) {
        var ok: [String] = []
        var bad: [String: String] = [:]
        for (path, stamp) in verified {
            guard FileStamp(path: path) == stamp else { bad[path] = changedReason; continue }
            do {
                try FileManager.default.trashItem(at: URL(fileURLWithPath: path), resultingItemURL: nil)
                // macOS can report success after only copying the item to Trash.
                if FileManager.default.fileExists(atPath: path) { bad[path] = "it is still in place" }
                else { ok.append(path) }
            } catch {
                bad[path] = error.localizedDescription
            }
        }
        return (ok, bad)
    }

    struct FolderInspection {
        var mediaFiles: [LocalMediaCandidate] = []
        /// Files that will not be checked against the server.
        var nonMediaCount = 0
        var totalBytes: Int64 = 0
        /// Every file the folder holds, to notice changes before trashing it.
        var stamps: [String: FileStamp] = [:]
        /// Why the folder itself must stay; nil when all of it can go to Trash.
        var keepReason: String? = nil
    }

    /// Scans a folder as it is now. Videos are always included, whatever the
    /// sync setting: trashing the folder would take them too.
    static func inspectFolder(at folderPath: String) -> FolderInspection {
        let rootURL = URL(fileURLWithPath: folderPath, isDirectory: true)
        let rootName = rootURL.lastPathComponent
        var out = FolderInspection()
        var unreadable = 0
        var unsupported = 0
        var hiddenMedia = 0
        var package: String?
        let rootDepth = rootURL.standardizedFileURL.pathComponents.count
        let keys: [URLResourceKey] = [.isRegularFileKey, .fileSizeKey, .isPackageKey, .isHiddenKey]

        guard let enumerator = FileManager.default.enumerator(
            at: rootURL,
            includingPropertiesForKeys: keys,
            options: [.skipsPackageDescendants], // hidden files go to Trash with the folder too
            errorHandler: { _, _ in unreadable += 1; return true }
        ) else {
            out.keepReason = "it could not be read"
            return out
        }

        for case let fileURL as URL in enumerator {
            guard let vals = try? fileURL.resourceValues(forKeys: Set(keys)) else { unreadable += 1; continue }
            if vals.isPackage == true && vals.isRegularFile != true {
                // Its contents are not scanned. A Photos library is a package.
                if package == nil || fileURL.pathExtension.lowercased() == "photoslibrary" {
                    package = fileURL.lastPathComponent
                }
                continue
            }
            guard vals.isRegularFile == true else { continue }
            let name = fileURL.lastPathComponent
            // Finder's own files and the metadata files it puts on other disks.
            if name == ".DS_Store" || name == ".localized" || name.hasPrefix("._") { continue }
            let path = fileURL.standardizedFileURL.path
            guard let stamp = FileStamp(path: path) else { unreadable += 1; continue }
            out.stamps[path] = stamp
            let size = stamp.size
            out.totalBytes += size
            let ext = fileURL.pathExtension.lowercased()
            let isVideo = videoExts.contains(ext)
            let supported = isVideo || photoExts.contains(ext)
            // Sync skips hidden items, so these are not on the server.
            let hidden = vals.isHidden == true
                || fileURL.standardizedFileURL.pathComponents.dropFirst(rootDepth).contains { $0.hasPrefix(".") }
            guard size >= 1024, supported, !hidden else {
                out.nonMediaCount += 1
                if size >= 1024 {
                    if isUnsupportedMedia(ext) { unsupported += 1 } else if supported { hiddenMedia += 1 }
                }
                continue
            }
            out.mediaFiles.append(LocalMediaCandidate(
                sourceKey: "file:\(fileURL.standardizedFileURL.path)",
                sourceKind: "folder",
                fileName: name,
                folderName: rootName,
                mediaKind: isVideo ? "video" : "photo",
                mime: UTType(filenameExtension: ext)?.preferredMIMEType ?? (isVideo ? "video/mp4" : "image/jpeg"),
                size: size,
                fileURL: fileURL,
                asset: nil
            ))
        }

        if let package {
            out.keepReason = "it contains \"\(package)\""
        } else if isProtectedFolder(folderPath) {
            out.keepReason = "macOS needs it"
        } else if unreadable > 0 {
            out.keepReason = "\(unreadable) item(s) in it could not be read"
        } else if unsupported > 0 {
            out.keepReason = "it holds \(unsupportedText(unsupported))"
        } else if hiddenMedia > 0 {
            out.keepReason = "it holds \(hiddenMedia) hidden photo(s) or video(s), which are not synced"
        }
        return out
    }

    /// The home folder, its standard folders, anything above them, and volume roots.
    static func isProtectedFolder(_ folderPath: String) -> Bool {
        let path = URL(fileURLWithPath: folderPath).resolvingSymlinksInPath().path
        let home = FileManager.default.homeDirectoryForCurrentUser.resolvingSymlinksInPath().path
        let standard = ["Applications", "Desktop", "Documents", "Downloads", "Library", "Movies", "Music", "Pictures", "Public"]
        if path == "/" || path == home || home.hasPrefix(path + "/") { return true }
        if standard.contains(where: { path == home + "/" + $0 }) { return true }
        let isVolume = (try? URL(fileURLWithPath: path).resourceValues(forKeys: [.isVolumeKey]))?.isVolume
        return isVolume == true
    }

    /// Moves an entire folder to macOS Trash (recoverable).
    static func trashFolder(at folderPath: String) throws {
        try FileManager.default.trashItem(at: URL(fileURLWithPath: folderPath, isDirectory: true), resultingItemURL: nil)
        if FileManager.default.fileExists(atPath: folderPath) {
            throw CocoaError(.fileWriteNoPermission)
        }
    }
}
