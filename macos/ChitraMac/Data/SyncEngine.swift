import Foundation
import SwiftUI

struct SyncProgressState {
    var running = false
    var phase: String = "Idle"
    var processed: Int = 0
    var total: Int = 0
    var uploaded: Int = 0
    var alreadyOnServer: Int = 0
    var failed: Int = 0
    /// Bytes sent of the file being uploaded; fileTotal is 0 between uploads.
    var currentFile: String? = nil
    var fileSent: Int64 = 0
    var fileTotal: Int64 = 0

    var fileProgressText: String? {
        guard fileTotal > 0 else { return nil }
        let fmt = { ByteCountFormatter.string(fromByteCount: $0, countStyle: .file) }
        return "\(fmt(fileSent)) of \(fmt(fileTotal)) (\(Int(100 * fileSent / fileTotal))%)"
    }
}

struct DeleteSummary {
    var deletedCount = 0
    var freedBytes: Int64 = 0
    var notOnServer = 0
    /// Why each other kept item was kept.
    var kept: [String] = []
    /// Set when nothing was attempted (server unreachable, signed out).
    var error: String? = nil

    var message: String {
        if let error { return "Nothing was deleted. \(error)" }
        var parts = ["Deleted \(deletedCount) item(s) from this Mac, \(ByteCountFormatter.string(fromByteCount: freedBytes, countStyle: .file))."]
        if deletedCount > 0 { parts.append("Empty the Trash (or Recently Deleted in Photos) to get the space back.") }
        if notOnServer > 0 { parts.append("Kept \(notOnServer) not found on the server; the next sync uploads them.") }
        for (reason, group) in Dictionary(grouping: kept, by: { $0 }).sorted(by: { $0.value.count > $1.value.count }).prefix(4) {
            parts.append("Kept \(group.count): \(reason).")
        }
        return parts.joined(separator: " ")
    }
}

struct VerifyResult {
    var confirmed: Set<String> = []
    /// The state each item was in when it was read for the check.
    var fileStamps: [String: FileStamp] = [:]
    var photosModified: [String: Date?] = [:]
    var notOnServer: Set<String> = []
    var unreadable: [String: String] = [:]
}

struct FolderBackupSummary: Identifiable, Hashable {
    let folderPath: String
    let folderName: String
    let totalMediaCount: Int
    let backedUpCount: Int
    let nonMediaCount: Int
    let totalBytes: Int64
    /// Why the folder itself must stay; only its backed-up files are trashed.
    let keepReason: String?

    var id: String { folderPath }
    var unbackedCount: Int { max(0, totalMediaCount - backedUpCount) }
    var isFullyBackedUp: Bool { totalMediaCount > 0 && unbackedCount == 0 }

    var deleteTitle: String {
        keepReason == nil
            ? "Move folder \"\(folderName)\" to Trash?"
            : "Move the backed-up photos and videos in \"\(folderName)\" to Trash?"
    }
    var deleteButton: String {
        keepReason == nil
            ? "Verify \(totalMediaCount) Files & Trash Folder"
            : "Verify \(totalMediaCount) Files & Trash Backed-Up Ones"
    }
    var deleteExplanation: String {
        if let keepReason {
            return "Every photo and video in \(folderPath), subfolders included, is checked against your server, and those found there move to Trash. Everything else stays. The folder itself stays because \(keepReason)."
        }
        let extra = nonMediaCount > 0
            ? " The \(nonMediaCount) other file(s) in it are not on the server and go to Trash with it."
            : ""
        return "Every photo and video in \(folderPath) is checked against your server first. If any is missing there, nothing is deleted.\(extra)"
    }
}

struct FolderDeleteResult {
    let ok: Bool
    let message: String
    let freedBytes: Int64
}

@MainActor
final class SyncEngine: ObservableObject {
    static let shared = SyncEngine(settings: .shared, ledger: .shared)

    @Published var progress = SyncProgressState()
    @Published var serverHealthy: Bool? = nil
    @Published var serverInfoText: String = "Checking server…"
    @Published var authState: AuthState? = nil
    @Published var photosAuthorized: Bool = MacMediaSources.hasPhotosAccess()
    @Published var albums: [MacAlbum] = []
    @Published var backedUpItems: [BackedUpRecord] = []
    @Published var folderSummaries: [FolderBackupSummary] = []
    @Published var verifiedKeys: Set<String> = []
    /// Progress text while items are being verified and deleted.
    @Published var deleteStatus: String? = nil
    @Published var logs: [String] = []
    @Published var lastSyncSummary: String? = nil

    /// Items that failed since launch go last, so they cannot hold up the rest.
    private var failedKeys: Set<String> = []
    /// Tests only: the error to give for a file name instead of uploading it.
    var uploadFault: ((String) -> Error?)?
    private var syncTask: Task<Void, Never>?
    private var autoTimer: Timer?
    private var folderScan = 0
    private var statusCheck = 0
    private var shownStatusCheck = 0
    private let settings: AppSettings
    private let ledger: SyncLedger

    init(settings: AppSettings, ledger: SyncLedger) {
        self.settings = settings
        self.ledger = ledger
        refreshBackedUpList()
        scheduleAutoSync()
    }

    private func log(_ msg: String) {
        let df = DateFormatter()
        df.dateFormat = "HH:mm:ss"
        logs.insert("[\(df.string(from: Date()))] \(msg)", at: 0)
        if logs.count > 200 { logs.removeLast(logs.count - 200) }
    }

    /// Asks the server only; local photos and folders are not read.
    func refreshServerStatus() async {
        statusCheck += 1
        let check = statusCheck
        let url = settings.serverURL
        let api = ChitraAPI(serverURL: url)
        let healthy: Bool, info: String
        do {
            let h = try await api.health()
            healthy = h.ok
            info = "Connected · \(h.itemsIndexed) items on server"
        } catch {
            healthy = false
            info = "Unreachable (\(error.localizedDescription))"
        }
        let auth = healthy ? try? await api.authState() : nil
        // Not a cancelled check, which says nothing about the server, nor an
        // answer older than the one shown or from the previous server.
        guard !Task.isCancelled, check > shownStatusCheck, url == settings.serverURL else { return }
        shownStatusCheck = check
        serverHealthy = healthy
        serverInfoText = info
        authState = auth
    }

    /// Adds folders to back up, and says what happened.
    func addFolders(_ paths: [String]) -> String {
        let names = paths.filter { settings.addFolder($0) }.map { "\"\(($0 as NSString).lastPathComponent)\"" }
        refreshFolderSummaries()
        if names.isEmpty { return "Already in the list. Press Sync Now on the Sync page to upload what is new." }
        return "Added \(names.joined(separator: ", ")). Press Sync Now on the Sync page to upload the photos and videos in it."
    }

    func refreshServerAndAuth() async {
        await refreshServerStatus()
        photosAuthorized = MacMediaSources.hasPhotosAccess()
        if photosAuthorized {
            albums = MacMediaSources.listPhotosAlbums()
        }
        refreshBackedUpList()
    }

    func login(name: String, password: String) async throws {
        let api = ChitraAPI(serverURL: settings.serverURL)
        let resp = try await api.login(name: name, password: password)
        AuthToken.current = resp.token
        log("Signed in as \(resp.user.name) (\(resp.user.role))")
        await refreshServerAndAuth()
    }

    func logout() async {
        let api = ChitraAPI(serverURL: settings.serverURL)
        await api.logout()
        AuthToken.current = nil
        log("Signed out")
        await refreshServerAndAuth()
    }

    func requestPhotosPermission() async {
        photosAuthorized = await MacMediaSources.requestPhotosAccess()
        if photosAuthorized {
            albums = MacMediaSources.listPhotosAlbums()
            log("Apple Photos access granted (\(albums.count) albums)")
        } else {
            log("Apple Photos access denied")
        }
    }

    func refreshBackedUpList() {
        backedUpItems = MacMediaSources.existingLocally(ledger.deletableRecords(for: settings.serverURL))
        refreshFolderSummaries()
    }

    func refreshFolderSummaries() {
        folderScan += 1
        let scan = folderScan
        let folders = settings.watchedFolders
        let synced = ledger.syncedStates(for: settings.serverURL)
        Task.detached(priority: .utility) {
            var summaries: [FolderBackupSummary] = []
            for path in folders where FileManager.default.fileExists(atPath: path) {
                let insp = MacMediaSources.inspectFolder(at: path)
                let backedCount = insp.mediaFiles.filter { item in
                    guard let state = synced[item.sourceKey], state.size == item.size else { return false }
                    return state.modified == nil || state.modified == insp.stamps[item.fileURL!.standardizedFileURL.path]?.modified
                }.count
                summaries.append(FolderBackupSummary(
                    folderPath: path,
                    folderName: URL(fileURLWithPath: path).lastPathComponent,
                    totalMediaCount: insp.mediaFiles.count,
                    backedUpCount: backedCount,
                    nonMediaCount: insp.nonMediaCount,
                    totalBytes: insp.totalBytes,
                    keepReason: insp.keepReason
                ))
            }
            await MainActor.run { [summaries] in
                // An older, slower scan must not replace a newer one.
                if scan == self.folderScan { self.folderSummaries = summaries }
            }
        }
    }

    func scheduleAutoSync() {
        autoTimer?.invalidate()
        autoTimer = nil
        let mins = settings.autoSyncMinutes
        guard mins > 0 else { return }
        autoTimer = Timer.scheduledTimer(withTimeInterval: TimeInterval(mins * 60), repeats: true) { [weak self] _ in
            Task { @MainActor in
                self?.startSync()
            }
        }
    }

    func startSync() {
        guard !progress.running, deleteStatus == nil else { return }
        syncTask = Task { [weak self] in
            await self?.runSync()
        }
    }

    func stopSync() {
        syncTask?.cancel()
        log("Stopping sync after the current step…")
    }

    private func runSync() async {
        let serverURL = settings.serverURL
        let api = ChitraAPI(serverURL: serverURL)
        let deviceName = Host.current().localizedName ?? "Mac"

        progress = SyncProgressState(running: true, phase: "Scanning Mac photos & folders…")
        defer {
            progress.running = false
            refreshBackedUpList()
        }

        await refreshServerStatus()
        if Task.isCancelled {
            progress.phase = "Stopped"
            lastSyncSummary = "Sync stopped"
            return
        }
        guard serverHealthy == true else {
            progress.phase = "Server not reachable"
            lastSyncSummary = "Not synced: the server does not answer"
            log("Not synced: \(serverInfoText)")
            return
        }
        // Check auth before scanning/uploading.
        if let auth = authState, auth.authRequired, auth.user == nil {
            progress.phase = "Sign in required"
            lastSyncSummary = "Not synced: sign in first (Settings → Account)"
            log("Sync paused: server requires sign-in (open Settings → Account)")
            return
        }

        let photosDenied = settings.syncPhotosLibrary && !MacMediaSources.hasPhotosAccess()
        let syncPhotos = settings.syncPhotosLibrary && !photosDenied
        let selectedAlbums = settings.selectedAlbumIds
        let folders = settings.watchedFolders
        let includeVideos = settings.includeVideos

        let synced = ledger.syncedStates(for: serverURL)
        let (count, found, problems): (Int, [LocalMediaCandidate], [String]) = await Task.detached(priority: .utility) {
            var all: [LocalMediaCandidate] = []
            var problems: [String] = photosDenied ? ["Apple Photos (no access)"] : []
            if syncPhotos {
                let items = MacMediaSources.scanPhotosLibrary(albumIds: selectedAlbums, includeVideos: includeVideos)
                if items.isEmpty && !selectedAlbums.isEmpty { problems.append("the selected Photos albums (empty or deleted)") }
                let sendable = items.filter {
                    !MacMediaSources.isUnsupportedMedia(($0.fileName as NSString).pathExtension.lowercased())
                }
                all += sendable
                if sendable.count < items.count {
                    problems.append("in Apple Photos: " + MacMediaSources.unsupportedText(items.count - sendable.count))
                }
            }
            if !folders.isEmpty {
                let res = MacMediaSources.scanFolders(folders, includeVideos: includeVideos)
                all += res.items
                problems += res.problems
            }
            let pending = all.filter { item in
                guard let state = synced[item.sourceKey] else { return true }
                // A file written since its last sync is checked again. So is a row
                // without a time, once. (Photos sizes are not always reported, so
                // Photos items are not compared.)
                guard let url = item.fileURL else { return false }
                return item.size != state.size || FileStamp(path: url.path)?.modified != state.modified
            }
            return (all.count, pending, problems)
        }.value
        let pending = found.filter { !failedKeys.contains($0.sourceKey) } + found.filter { failedKeys.contains($0.sourceKey) }
        let skippedText = problems.isEmpty ? "" : ". Not backed up: " + problems.joined(separator: "; ")

        if pending.isEmpty {
            progress.phase = "Up to date"
            lastSyncSummary = "Up to date (\(count) items scanned)" + skippedText
            log("Sync complete: nothing new to back up (\(count) items)" + skippedText)
            return
        }

        progress.total = pending.count
        progress.phase = "Checking \(pending.count) items…"
        log("Found \(pending.count) new items to sync (\(count) total)")

        let stopReason = await syncPending(pending, api: api, serverURL: serverURL, device: deviceName)

        let summary = "Uploaded \(progress.uploaded), \(progress.alreadyOnServer) already on server"
            + (progress.failed > 0 ? ", \(progress.failed) failed" : "") + skippedText
        if let stopReason {
            progress.phase = "Stopped"
            lastSyncSummary = "Stopped: \(stopReason) (\(summary))"
        } else {
            progress.phase = "Done"
            lastSyncSummary = summary
        }
        log("Sync \(stopReason == nil ? "finished" : "stopped"): \(lastSyncSummary ?? summary)")
    }

    /// An item read and hashed, waiting for the server's answer.
    private struct PreparedItem {
        let item: LocalMediaCandidate
        let fileURL: URL
        let isTemp: Bool
        /// Modification time read before hashing; nil for Photos items.
        var modified: Double?
        var hash: String
        var size: Int64
    }

    static let checkBatchFiles = 200
    /// Photos items are exported to temp files, so a batch also ends at this size.
    static let checkBatchTempBytes: Int64 = 1 << 30

    /// Asks the server about many files in one request, then uploads only the
    /// missing ones. Returns why it stopped early, or nil.
    private func syncPending(
        _ pending: [LocalMediaCandidate], api: ChitraAPI, serverURL: String, device: String
    ) async -> String? {
        var next = 0
        var consecutiveFailures = 0
        // Content uploaded in this run. A batch is checked before any of it is
        // uploaded, so a second copy in the same batch is only caught here.
        var sentIds: [String: String?] = [:]

        func fail(_ item: LocalMediaCandidate, _ error: Error) {
            failedKeys.insert(item.sourceKey)
            progress.failed += 1
            progress.processed += 1
            log("Failed \(item.fileName): \(error.localizedDescription)")
        }
        func record(_ p: PreparedItem, serverId: String?) {
            failedKeys.remove(p.item.sourceKey)
            ledger.recordBackedUp(
                sourceKey: p.item.sourceKey, sourceKind: p.item.sourceKind, serverURL: serverURL,
                serverId: serverId, fileName: p.item.fileName, folderName: p.item.folderName,
                size: p.size, contentHash: p.hash, mediaKind: p.item.mediaKind, modified: p.modified
            )
        }

        while next < pending.count {
            var batch: [PreparedItem] = []
            var tempBytes: Int64 = 0
            defer { for p in batch where p.isTemp { try? FileManager.default.removeItem(at: p.fileURL) } }

            while next < pending.count, batch.count < Self.checkBatchFiles, tempBytes < Self.checkBatchTempBytes {
                if Task.isCancelled { return "cancelled" }
                let item = pending[next]
                next += 1
                progress.phase = "Checking \(next) of \(pending.count)…"
                do {
                    let p = try await prepare(item)
                    batch.append(p)
                    if p.isTemp { tempBytes += p.size }
                } catch {
                    if Task.isCancelled { return "cancelled" }
                    fail(item, error)
                }
            }
            if batch.isEmpty { continue }

            let exists: [Bool]
            do {
                exists = try await checkOnServer(batch.map {
                    CheckFileEntry(name: $0.item.fileName, size: $0.size, hash: $0.hash)
                }, api: api)
            } catch {
                return Task.isCancelled ? "cancelled" : error.localizedDescription
            }

            var missing: [PreparedItem] = []
            for (p, onServer) in zip(batch, exists) {
                guard onServer else { missing.append(p); continue }
                record(p, serverId: nil)
                progress.alreadyOnServer += 1
                progress.processed += 1
            }

            for var p in missing {
                if Task.isCancelled { return "cancelled" }
                do {
                    if !p.isTemp {
                        // It may have changed while earlier files uploaded.
                        p.modified = FileStamp(path: p.fileURL.path)?.modified
                        (p.hash, p.size) = try await hashFile(p.fileURL)
                    }
                } catch {
                    fail(p.item, error)
                    continue
                }
                if let id = sentIds[p.hash] {
                    record(p, serverId: id)
                    progress.alreadyOnServer += 1
                    progress.processed += 1
                    continue
                }
                do {
                    let resp = try await upload(p, api: api, device: device)
                    consecutiveFailures = 0
                    if resp.indexed {
                        record(p, serverId: resp.id)
                        sentIds[p.hash] = .some(resp.id)
                        if resp.duplicate == true { progress.alreadyOnServer += 1 } else { progress.uploaded += 1 }
                    } else {
                        progress.failed += 1
                        log("Skipped \(p.item.fileName): \(resp.reason ?? "not indexed")")
                    }
                    progress.processed += 1
                } catch {
                    if Task.isCancelled { return "cancelled" }
                    fail(p.item, error)
                    consecutiveFailures += 1
                    if consecutiveFailures >= 5 { return "5 uploads in a row failed" }
                }
            }
        }
        return nil
    }

    private func hashFile(_ url: URL) async throws -> (hash: String, size: Int64) {
        try await Task.detached(priority: .utility) { try ContentHash.ofFile(at: url) }.value
    }

    private func prepare(_ item: LocalMediaCandidate) async throws -> PreparedItem {
        if let url = item.fileURL {
            let modified = FileStamp(path: url.path)?.modified
            let hashed = try await hashFile(url)
            return PreparedItem(item: item, fileURL: url, isTemp: false, modified: modified, hash: hashed.hash, size: hashed.size)
        }
        guard let asset = item.asset else { throw CocoaError(.fileNoSuchFile) }
        let url = try await MacMediaSources.exportAssetToTempFile(asset)
        do {
            let hashed = try await hashFile(url)
            return PreparedItem(item: item, fileURL: url, isTemp: true, modified: nil, hash: hashed.hash, size: hashed.size)
        } catch {
            try? FileManager.default.removeItem(at: url)
            throw error
        }
    }

    private func upload(_ p: PreparedItem, api: ChitraAPI, device: String) async throws -> UploadedItemResp {
        progress.phase = "Uploading \(p.item.fileName)…"
        progress.currentFile = p.item.sourceKey
        progress.fileSent = 0
        progress.fileTotal = p.size
        defer {
            progress.currentFile = nil
            progress.fileSent = 0
            progress.fileTotal = 0
        }
        if let error = uploadFault?(p.item.fileName) { throw error }
        let key = p.item.sourceKey
        return try await api.uploadFile(
            fileURL: p.fileURL, fileName: p.item.fileName, mime: p.item.mime,
            folder: p.item.folderName, device: device
        ) { [weak self] sent, total in
            Task { @MainActor in
                // Late reports must not touch the next file's numbers.
                guard let self, self.progress.currentFile == key, sent > self.progress.fileSent else { return }
                self.progress.fileSent = sent
                self.progress.fileTotal = total
            }
        }
    }

    /// One answer per file. Throws a readable error when the server gives none.
    private func checkOnServer(_ entries: [CheckFileEntry], api: ChitraAPI) async throws -> [Bool] {
        let exists: [Bool]
        do {
            exists = try await api.checkUploads(entries)
        } catch ChitraAPIError.http(401, _) {
            throw ChitraAPIError.network("Sign in first: Settings → Account.")
        } catch {
            throw ChitraAPIError.network("The server could not confirm the files: \(error.localizedDescription)")
        }
        guard exists.count == entries.count else {
            throw ChitraAPIError.network("Unexpected server response during verification.")
        }
        return exists
    }

    /// Checks items against the server by the content they have on this Mac now,
    /// not the hash saved at sync time. Throws when the server gives no answer:
    /// that is not the same as "not on the server".
    func verifyOnServer(_ records: [BackedUpRecord]) async throws -> VerifyResult {
        guard deleteStatus == nil else { throw ChitraAPIError.network("Another check or delete is still running.") }
        deleteStatus = "Checking \(records.count) item(s)…"
        defer {
            deleteStatus = nil
            refreshBackedUpList()
        }
        return try await verify(records, serverURL: settings.serverURL)
    }

    /// The caller owns `deleteStatus` and fixes the server for the whole operation.
    private func verify(_ records: [BackedUpRecord], serverURL: String) async throws -> VerifyResult {
        var result = VerifyResult()
        var entries: [(key: String, entry: CheckFileEntry)] = []

        for (i, record) in records.enumerated() {
            if i % 10 == 0 { deleteStatus = "Checking \(i + 1) of \(records.count)…" }
            do {
                let hashed: (hash: String, size: Int64)
                if let path = record.localFilePath {
                    // Read before the content, so any later write shows.
                    result.fileStamps[path] = FileStamp(path: path)
                    hashed = try await Task.detached(priority: .userInitiated) {
                        try ContentHash.ofFile(at: URL(fileURLWithPath: path))
                    }.value
                } else if let id = record.photosLocalIdentifier {
                    let res = try await MacMediaSources.hashAsset(localIdentifier: id)
                    result.photosModified[id] = .some(res.modified)
                    hashed = (res.hash, res.size)
                } else { continue }
                entries.append((record.sourceKey, CheckFileEntry(name: record.fileName, size: hashed.size, hash: hashed.hash)))
            } catch {
                result.unreadable[record.sourceKey] = "could not be read (\(error.localizedDescription))"
            }
        }

        let api = ChitraAPI(serverURL: serverURL)
        for start in stride(from: 0, to: entries.count, by: Self.checkBatchFiles) {
            let slice = entries[start..<min(start + Self.checkBatchFiles, entries.count)]
            let exists = try await checkOnServer(slice.map(\.entry), api: api)
            for (item, ok) in zip(slice, exists) {
                if ok { result.confirmed.insert(item.key) } else { result.notOnServer.insert(item.key) }
            }
        }
        verifiedKeys.subtract(records.map(\.sourceKey))
        verifiedKeys.formUnion(result.confirmed)
        ledger.forget(sourceKeys: Array(result.notOnServer), serverURL: serverURL)
        return result
    }

    /// Verifies every item, then deletes only the ones the server confirmed
    /// (Photos -> Recently Deleted, files -> Trash).
    func verifyAndDelete(_ selected: [BackedUpRecord]) async -> DeleteSummary {
        guard deleteStatus == nil else { return DeleteSummary(error: "Another check or delete is still running.") }
        deleteStatus = "Checking \(selected.count) item(s)…"
        defer {
            deleteStatus = nil
            refreshBackedUpList()
        }
        return await deleteVerified(selected, serverURL: settings.serverURL)
    }

    /// The caller owns `deleteStatus`.
    private func deleteVerified(_ selected: [BackedUpRecord], serverURL: String) async -> DeleteSummary {

        let check: VerifyResult
        do {
            check = try await verify(selected, serverURL: serverURL)
        } catch {
            log("Delete stopped: \(error.localizedDescription)")
            return DeleteSummary(error: error.localizedDescription)
        }

        var summary = DeleteSummary(notOnServer: check.notOnServer.count, kept: Array(check.unreadable.values))
        var deletedKeys: [String] = []
        let safe = selected.filter { check.confirmed.contains($0.sourceKey) }
        deleteStatus = "Deleting \(safe.count) item(s)…"

        let files = safe.filter { $0.localFilePath != nil }
        var stamps: [String: FileStamp] = [:]
        for path in files.compactMap(\.localFilePath) {
            if let stamp = check.fileStamps[path] { stamps[path] = stamp }
            else { summary.kept.append(MacMediaSources.changedReason) }
        }
        let trashed = await Task.detached(priority: .userInitiated) { [stamps] in
            MacMediaSources.trashLocalFiles(stamps)
        }.value
        let trashedPaths = Set(trashed.deletedPaths)
        for item in files where trashedPaths.contains(item.localFilePath!) {
            deletedKeys.append(item.sourceKey)
            summary.freedBytes += item.size
        }
        for (path, reason) in trashed.failed {
            summary.kept.append(reason == MacMediaSources.changedReason ? reason : "could not be moved to Trash")
            log("Could not trash \(path): \(reason)")
        }

        let photos = safe.filter { $0.photosLocalIdentifier != nil }
        if !photos.isEmpty {
            do {
                let res = try await MacMediaSources.deletePhotosAssets(
                    verified: check.photosModified.filter { id, _ in photos.contains { $0.photosLocalIdentifier == id } })
                for item in photos where res.deleted.contains(item.photosLocalIdentifier!) {
                    deletedKeys.append(item.sourceKey)
                    summary.freedBytes += item.size
                }
                summary.kept += res.blocked.values
            } catch {
                summary.kept += photos.map { _ in "Apple Photos did not delete it (\(error.localizedDescription))" }
            }
        }

        ledger.markDeletedLocally(sourceKeys: deletedKeys, serverURL: serverURL)
        summary.deletedCount = deletedKeys.count
        log(summary.message)
        return summary
    }

    /// Verifies every photo and video in the folder as it is now. The folder goes
    /// to Trash only when all of them are on the server. A folder that must stay
    /// (see FolderInspection.keepReason) keeps everything but its verified files.
    func verifyAndTrashFolder(at folderPath: String) async -> FolderDeleteResult {
        func refused(_ message: String) -> FolderDeleteResult {
            log("Folder not deleted: \(message)")
            return FolderDeleteResult(ok: false, message: message, freedBytes: 0)
        }
        guard !progress.running else { return refused("Wait for the sync to finish, or stop it first.") }
        guard deleteStatus == nil else { return refused("Another check or delete is still running.") }
        guard FileManager.default.fileExists(atPath: folderPath) else {
            return refused("The folder is not there (is its drive connected?).")
        }

        let serverURL = settings.serverURL
        deleteStatus = "Scanning folder…"
        defer { deleteStatus = nil }
        let insp = await Task.detached(priority: .userInitiated) {
            MacMediaSources.inspectFolder(at: folderPath)
        }.value
        guard !insp.mediaFiles.isEmpty else { return refused("No photos or videos found in this folder.") }

        let records = insp.mediaFiles.map { item in
            BackedUpRecord(
                sourceKey: item.sourceKey, sourceKind: item.sourceKind, serverURL: serverURL, serverId: nil,
                fileName: item.fileName, folderName: item.folderName, size: item.size, contentHash: nil,
                mediaKind: item.mediaKind, backedUpAt: 0, deletedLocally: false
            )
        }

        if let reason = insp.keepReason {
            let res = await deleteVerified(records, serverURL: serverURL)
            refreshBackedUpList()
            return FolderDeleteResult(
                ok: res.deletedCount > 0,
                message: res.message + " The folder itself stays because \(reason).",
                freedBytes: res.freedBytes
            )
        }

        let check: VerifyResult
        do {
            check = try await verify(records, serverURL: serverURL)
        } catch {
            return refused("Nothing was deleted. \(error.localizedDescription)")
        }
        let unconfirmed = records.count - check.confirmed.count
        guard unconfirmed == 0 else {
            refreshBackedUpList()
            return refused("Nothing was deleted: \(unconfirmed) of \(records.count) photos and videos are not confirmed on the server. Run Sync first.")
        }

        // The whole folder goes, so it must hold exactly what was checked.
        deleteStatus = "Moving folder to Trash…"
        let now = await Task.detached(priority: .userInitiated) {
            MacMediaSources.inspectFolder(at: folderPath)
        }.value
        guard now.keepReason == nil, now.stamps == insp.stamps else {
            return refused("Nothing was deleted: the folder changed while it was being checked. Try again.")
        }

        do {
            try MacMediaSources.trashFolder(at: folderPath)
        } catch {
            return refused("Could not move the folder to Trash: \(error.localizedDescription)")
        }
        ledger.markDeletedLocally(sourceKeys: records.map(\.sourceKey), serverURL: serverURL)
        settings.removeFolder(folderPath)
        refreshBackedUpList()

        let sizeText = ByteCountFormatter.string(fromByteCount: insp.totalBytes, countStyle: .file)
        log("Moved backed-up folder to Trash: \(folderPath) (\(records.count) verified files, \(sizeText))")
        return FolderDeleteResult(
            ok: true,
            message: "Moved the folder to Trash (\(records.count) verified files, \(sizeText)). Empty the Trash to get the space back.",
            freedBytes: insp.totalBytes
        )
    }
}
