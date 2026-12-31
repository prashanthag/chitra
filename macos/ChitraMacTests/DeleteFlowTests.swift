import Photos
import XCTest
@testable import ChitraMac

/// Runs server/app.py on a free local port against scratch folders.
final class LocalServer {
    let url: String
    let dir: URL
    private let process = Process()

    init() throws {
        let repo = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        let port = Int.random(in: 20_000..<60_000)
        url = "http://127.0.0.1:\(port)"
        dir = FileManager.default.temporaryDirectory.appendingPathComponent("chitra-srv-\(UUID().uuidString)")
        let photos = dir.appendingPathComponent("photos")
        try FileManager.default.createDirectory(at: photos, withIntermediateDirectories: true)
        process.executableURL = repo.appendingPathComponent(".venv/bin/python")
        process.arguments = ["app.py"]
        process.currentDirectoryURL = repo.appendingPathComponent("server")
        process.environment = [
            "PHOTO_ROOT": photos.path, "CACHE_DIR": dir.appendingPathComponent("cache").path,
            "HOST": "127.0.0.1", "PORT": "\(port)", "USE_CUDA": "0", "CHITRA_READONLY": "0",
            "PATH": "/opt/homebrew/bin:/usr/bin:/bin",
        ]
        let log = dir.appendingPathComponent("server.log")
        FileManager.default.createFile(atPath: log.path, contents: nil)
        process.standardOutput = try FileHandle(forWritingTo: log)
        process.standardError = FileHandle.nullDevice
        try process.run()
    }

    /// How many requests to this path the server has answered.
    func requests(_ path: String) -> Int {
        let log = (try? String(contentsOf: dir.appendingPathComponent("server.log"), encoding: .utf8)) ?? ""
        return log.components(separatedBy: "\n").filter { $0.hasPrefix("[req] POST \(path) ") }.count
    }

    func waitUntilUp() async throws {
        for _ in 0..<150 {
            if (try? await ChitraAPI(serverURL: url).health()) != nil { return }
            try await Task.sleep(for: .milliseconds(200))
        }
        XCTFail("local server did not start")
    }

    func stop() {
        if process.isRunning { process.terminate(); process.waitUntilExit() }
    }

    func remove() {
        stop()
        try? FileManager.default.removeItem(at: dir)
    }
}

/// MAC-1..MAC-9 (docs/bugs.md): deleting local copies, end to end.
/// Each run leaves a few small files in the Trash, named after a UUID: macOS
/// does not let the test app list the Trash to remove them.
@MainActor
final class DeleteFlowTests: XCTestCase {
    private var server: LocalServer!
    private var root: URL!
    private var suite: String!
    private var settings: AppSettings!
    private var ledger: SyncLedger!
    private var engine: SyncEngine!
    private let fm = FileManager.default
    private let token = UUID().uuidString

    override func setUp() async throws {
        server = try LocalServer()
        try await server.waitUntilUp()
        root = fm.temporaryDirectory.appendingPathComponent("chitra-del-\(token)").resolvingSymlinksInPath()
        try fm.createDirectory(at: root, withIntermediateDirectories: true)
        suite = "chitra-test-\(UUID().uuidString)"
        settings = AppSettings(defaults: UserDefaults(suiteName: suite)!)
        settings.serverURL = server.url
        settings.syncPhotosLibrary = false
        settings.autoSyncMinutes = 0
        ledger = SyncLedger(path: server.dir.appendingPathComponent("ledger.sqlite3").path)
        engine = SyncEngine(settings: settings, ledger: ledger)
    }

    override func tearDown() async throws {
        server.remove()
        try? fm.removeItem(at: root)
    }

    @discardableResult
    private func file(_ path: String, bytes: Int = 400_000) throws -> URL {
        var url = root.appendingPathComponent(path)
        url = url.deletingLastPathComponent().appendingPathComponent("\(token)-\(url.lastPathComponent)")
        try fm.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data((0..<bytes).map { _ in UInt8.random(in: 0...255) }).write(to: url)
        return url
    }

    private func exists(_ url: URL) -> Bool { fm.fileExists(atPath: url.path) }

    private func sync() async throws {
        settings.watchedFolders = [root.path]
        engine.startSync()
        repeat { try await Task.sleep(for: .milliseconds(50)) } while engine.progress.running
    }

    func testSyncedFilesAreDeletedAndUnsyncedOnesAreNot() async throws { // MAC-1
        let a = try file("a.jpg"), b = try file("sub/b.mp4")
        try await sync()
        XCTAssertEqual(engine.progress.uploaded, 2, "\(engine.logs)")
        XCTAssertEqual(engine.backedUpItems.count, 2)
        let late = try file("late.jpg")

        let res = await engine.verifyAndDelete(engine.backedUpItems)
        XCTAssertEqual(res.deletedCount, 2, res.message)
        XCTAssertFalse(exists(a)); XCTAssertFalse(exists(b))
        XCTAssertTrue(exists(late))
        XCTAssertTrue(engine.backedUpItems.isEmpty)
        XCTAssertNil(engine.deleteStatus)
    }

    func testFileChangedAfterSyncIsKept() async throws { // MAC-2
        let a = try file("a.jpg")
        try await sync()
        try file("a.jpg") // same name and size, new content
        let res = await engine.verifyAndDelete(engine.backedUpItems)
        XCTAssertEqual(res.deletedCount, 0)
        XCTAssertEqual(res.notOnServer, 1)
        XCTAssertTrue(exists(a))
    }

    func testUnreachableServerIsReportedAsSuch() async throws { // MAC-5
        let a = try file("a.jpg")
        try await sync()
        server.stop()
        let res = await engine.verifyAndDelete(engine.backedUpItems)
        XCTAssertNotNil(res.error)
        XCTAssertEqual(res.notOnServer, 0)
        XCTAssertTrue(exists(a))
    }

    func testSignedOutIsReportedAsSuch() async throws { // MAC-5
        let a = try file("a.jpg")
        try await sync()
        var req = URLRequest(url: URL(string: server.url + "/api/users")!)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = Data(#"{"name":"tester","password":"scratch-password"}"#.utf8)
        let cfg = URLSessionConfiguration.ephemeral
        cfg.httpCookieStorage = nil
        let (_, resp) = try await URLSession(configuration: cfg).data(for: req)
        XCTAssertEqual((resp as? HTTPURLResponse)?.statusCode, 200)
        let res = await engine.verifyAndDelete(engine.backedUpItems)
        XCTAssertTrue(res.error?.contains("Sign in") == true, res.message)
        XCTAssertTrue(exists(a))
    }

    func testFolderHoldingAPhotosLibraryKeepsTheLibrary() async throws { // MAC-3
        let a = try file("a.jpg")
        try await sync()
        let late = try file("late.jpg"), other = try file("notes.txt")
        let inLibrary = try file("Photos Library.photoslibrary/originals/x.jpg")
        let res = await engine.verifyAndTrashFolder(at: root.path)
        XCTAssertTrue(res.ok, res.message)
        XCTAssertTrue(res.message.contains("Photos Library.photoslibrary"), res.message)
        XCTAssertFalse(exists(a))
        XCTAssertTrue(exists(late)); XCTAssertTrue(exists(other)); XCTAssertTrue(exists(inLibrary))
        XCTAssertEqual(settings.watchedFolders, [root.path])
    }

    func testFolderIsTrashedOnlyWhenEveryVideoIsOnTheServer() async throws { // MAC-4
        try file("a.jpg"); let v = try file("v.mp4")
        settings.includeVideos = false
        try await sync()
        let refused = await engine.verifyAndTrashFolder(at: root.path)
        XCTAssertFalse(refused.ok)
        XCTAssertTrue(exists(v))

        settings.includeVideos = true
        try await sync()
        let done = await engine.verifyAndTrashFolder(at: root.path)
        XCTAssertTrue(done.ok, done.message)
        XCTAssertFalse(exists(root))
    }

    func testRestoredOrReplacedFileIsSyncedAgain() async throws { // MAC-8
        try file("a.jpg"); let b = try file("b.jpg")
        try await sync()
        let first = engine.backedUpItems.filter { $0.fileName.hasSuffix("-a.jpg") }
        let res = await engine.verifyAndDelete(first)
        XCTAssertEqual(res.deletedCount, 1, res.message)
        try file("a.jpg")                // new file under a deleted name
        try file("b.jpg", bytes: 500_000) // replaced
        try await sync()
        XCTAssertEqual(engine.progress.uploaded, 2, "\(engine.logs)")
        XCTAssertEqual(engine.backedUpItems.count, 2)
        XCTAssertTrue(exists(b))
    }

    func testFilesAreCheckedInBatchesAndOnlyMissingOnesSent() async throws { // MAC-10
        for i in 0..<205 { try file("n\(i).jpg", bytes: 2_000) }
        try await sync()
        XCTAssertEqual(engine.progress.uploaded, 205, "\(engine.logs.prefix(5))")
        XCTAssertEqual(server.requests("/api/upload/check"), 2)
        XCTAssertEqual(server.requests("/api/upload"), 205)

        // A Mac that has forgotten everything sends nothing again.
        ledger.clear(for: server.url)
        try file("new.jpg", bytes: 2_000)
        try await sync()
        XCTAssertEqual(engine.progress.alreadyOnServer, 205)
        XCTAssertEqual(engine.progress.uploaded, 1)
        XCTAssertEqual(engine.progress.processed, 206)
        XCTAssertEqual(server.requests("/api/upload/check"), 4)
        XCTAssertEqual(server.requests("/api/upload"), 206)
        XCTAssertEqual(engine.backedUpItems.count, 206)
    }

    func testTwoCopiesInOneBatchAreSentOnce() async throws { // MAC-10
        let a = try file("a.jpg")
        try fm.copyItem(at: a, to: root.appendingPathComponent("\(token)-copy.jpg"))
        try await sync()
        XCTAssertEqual(server.requests("/api/upload"), 1)
        XCTAssertEqual(engine.progress.uploaded, 1)
        XCTAssertEqual(engine.progress.alreadyOnServer, 1)
        XCTAssertEqual(engine.backedUpItems.count, 2)
    }

    func testUnreadableFileDoesNotStopTheRest() async throws { // MAC-10
        for i in 0..<6 {
            let bad = try file("a\(i).jpg")
            try fm.setAttributes([.posixPermissions: 0], ofItemAtPath: bad.path)
        }
        try file("z.jpg")
        try await sync()
        XCTAssertEqual(engine.progress.failed, 6)
        XCTAssertEqual(engine.progress.uploaded, 1, "\(engine.logs)")
        XCTAssertEqual(engine.progress.processed, 7)
    }

    func testServerLostDuringSyncStopsItWithTheReason() async throws { // MAC-10
        try file("a.jpg")
        settings.watchedFolders = [root.path]
        engine.startSync()
        let deadline = Date().addingTimeInterval(10)
        while engine.progress.total == 0, Date() < deadline { await Task.yield() }
        XCTAssertEqual(engine.progress.total, 1)
        server.stop() // it was there when the sync began
        while engine.progress.running { try await Task.sleep(for: .milliseconds(20)) }
        XCTAssertEqual(engine.progress.uploaded, 0)
        XCTAssertTrue(engine.lastSyncSummary?.hasPrefix("Stopped: The server could not confirm") == true, engine.lastSyncSummary ?? "")
        XCTAssertTrue(engine.backedUpItems.isEmpty)
    }

    func testUploadReportsBytesSent() async throws { // MAC-11
        let a = try file("a.mp4", bytes: 6_000_000)
        final class Seen: @unchecked Sendable {
            private let lock = NSLock(); private var all: [(Int64, Int64)] = []
            func add(_ s: Int64, _ t: Int64) { lock.lock(); all.append((s, t)); lock.unlock() }
            var values: [(Int64, Int64)] { lock.lock(); defer { lock.unlock() }; return all }
        }
        let seen = Seen()
        _ = try await ChitraAPI(serverURL: server.url).uploadFile(
            fileURL: a, fileName: "a.mp4", mime: "video/mp4", folder: nil, device: "test") { seen.add($0, $1) }
        let values = seen.values
        XCTAssertGreaterThan(values.last?.0 ?? 0, 6_000_000)
        XCTAssertEqual(values.last?.0, values.last?.1)
        XCTAssertEqual(values.map(\.0), values.map(\.0).sorted())
    }

    func testStopKeepsWhatWasDoneAndCountsNoFailure() async throws { // MAC-12
        for i in 0..<12 { try file("s\(i).jpg", bytes: 3_000_000) }
        settings.watchedFolders = [root.path]
        engine.startSync()
        // Stop while a file is on its way.
        while engine.progress.uploaded < 2 || engine.progress.currentFile == nil { await Task.yield() }
        engine.stopSync()
        while engine.progress.running { try await Task.sleep(for: .milliseconds(20)) }
        XCTAssertEqual(engine.progress.failed, 0, "\(engine.logs)")
        XCTAssertLessThan(engine.progress.uploaded, 12)
        XCTAssertTrue(engine.lastSyncSummary?.hasPrefix("Stopped: cancelled") == true)
        try await sync()
        XCTAssertEqual(engine.backedUpItems.count, 12)
    }

    func testThumbnailOfALocalPhoto() async throws { // MAC-11
        let url = root.appendingPathComponent("\(token)-pic.png")
        let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: 200, pixelsHigh: 100, bitsPerSample: 8,
                                   samplesPerPixel: 3, hasAlpha: false, isPlanar: false,
                                   colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
        try rep.representation(using: .png, properties: [:])!.write(to: url)
        func record(_ path: String) -> BackedUpRecord {
            BackedUpRecord(sourceKey: "file:" + path, sourceKind: "folder", serverURL: "", serverId: nil,
                           fileName: "pic.png", folderName: "", size: 1, contentHash: nil, mediaKind: "photo",
                           backedUpAt: 0, deletedLocally: false)
        }
        let image = await LocalThumbnails.image(for: record(url.path))
        XCTAssertNotNil(image)
        let none = await LocalThumbnails.image(for: record(root.path + "/missing.png"))
        XCTAssertNil(none)
    }

    /// Runs `change` once the check has read its first files.
    private func duringCheck(_ change: () throws -> Void) async throws {
        while engine.deleteStatus?.hasPrefix("Checking 1 of") != true { await Task.yield() }
        while engine.deleteStatus?.hasPrefix("Checking 1 of") == true { await Task.yield() }
        XCTAssertTrue(engine.deleteStatus?.hasPrefix("Checking") == true, "too late: \(engine.deleteStatus ?? "nil")")
        try change()
    }

    func testFileAddedWhileFolderIsCheckedStopsTheDelete() async throws { // MAC-13
        for i in 0..<300 { try file("n\(i).jpg", bytes: 2_000) }
        try await sync()
        async let result = engine.verifyAndTrashFolder(at: root.path)
        var late: URL!
        try await duringCheck { late = try file("late.jpg") }
        let res = await result
        XCTAssertFalse(res.ok)
        XCTAssertTrue(res.message.contains("changed"), res.message)
        XCTAssertTrue(exists(late))
    }

    func testFileChangedDuringTheCheckIsKept() async throws { // MAC-14
        for i in 0..<300 { try file("n\(i).jpg", bytes: 2_000) }
        try await sync()
        let items = engine.backedUpItems
        let first = URL(fileURLWithPath: items[0].localFilePath!)
        async let result = engine.verifyAndDelete(items)
        try await duringCheck { try Data(repeating: 7, count: 2_000).write(to: first) }
        let res = await result
        XCTAssertEqual(res.deletedCount, 299, res.message)
        XCTAssertTrue(res.message.contains("changed while"), res.message)
        XCTAssertTrue(exists(first))
    }

    func testFileStampSeesAWriteThatKeepsSizeAndDate() throws { // MAC-14
        let a = try file("a.jpg", bytes: 2_000)
        let date = try fm.attributesOfItem(atPath: a.path)[.modificationDate]!
        let before = FileStamp(path: a.path)!
        let h = try FileHandle(forWritingTo: a)
        try h.write(contentsOf: Data(repeating: 9, count: 100)); try h.close()
        try fm.setAttributes([.modificationDate: date], ofItemAtPath: a.path)
        XCTAssertEqual(MacMediaSources.trashLocalFiles([a.path: before]).failed[a.path], MacMediaSources.changedReason)
        XCTAssertTrue(exists(a))
    }

    func testFolderWithHiddenOrUnsupportedPhotosStays() async throws { // MAC-13, MAC-18
        let a = try file("a.jpg")
        let hidden = try file(".private/b.jpg")
        try await sync()
        let res = await engine.verifyAndTrashFolder(at: root.path)
        XCTAssertTrue(res.message.contains("hidden"), res.message)
        XCTAssertFalse(exists(a)); XCTAssertTrue(exists(hidden))

        try fm.removeItem(at: hidden)
        let c = try file("c.jpg"), raw = try file("d.cr3")
        try await sync()
        let res2 = await engine.verifyAndTrashFolder(at: root.path)
        XCTAssertTrue(res2.message.contains("does not accept"), res2.message)
        XCTAssertFalse(exists(c)); XCTAssertTrue(exists(raw))
    }

    func testItemTheServerLostIsUploadedAgain() async throws { // MAC-15
        try file("a.jpg")
        try await sync()
        // A server that lost it: same address, but never told about the item.
        let b = try file("b.jpg")
        ledger.recordBackedUp(sourceKey: "file:\(b.path)", sourceKind: "folder", serverURL: server.url, serverId: nil,
                              fileName: b.lastPathComponent, folderName: "", size: 400_000, contentHash: nil,
                              mediaKind: "photo", modified: FileStamp(path: b.path)!.modified)
        try await sync()
        XCTAssertEqual(engine.progress.uploaded, 0)
        engine.refreshBackedUpList()
        let check = try await engine.verifyOnServer(engine.backedUpItems)
        XCTAssertEqual(check.notOnServer.count, 1)
        try await sync()
        XCTAssertEqual(engine.progress.uploaded, 1, "\(engine.logs)")
    }

    func testFileRewrittenAtTheSameSizeIsUploadedAgain() async throws { // MAC-15
        try file("a.jpg")
        try await sync()
        try file("a.jpg")
        try await sync()
        XCTAssertEqual(engine.progress.uploaded, 1, "\(engine.logs)")
        try await sync()
        XCTAssertEqual(engine.progress.processed, 0)
    }

    func testLedgerFromAnOlderVersionIsCheckedOnce() async throws { // MAC-15
        let a = try file("a.jpg")
        try await sync()
        ledger.recordBackedUp(sourceKey: "file:\(a.path)", sourceKind: "folder", serverURL: server.url, serverId: nil,
                              fileName: a.lastPathComponent, folderName: "", size: 400_000, contentHash: "old", mediaKind: "photo")
        try await sync()
        XCTAssertEqual(engine.progress.alreadyOnServer, 1)
        XCTAssertEqual(engine.progress.uploaded, 0)
        try await sync()
        XCTAssertEqual(engine.progress.processed, 0)
    }

    func testSyncSaysWhatItCouldNotBackUp() async throws { // MAC-16, MAC-18
        try file("raw.cr2"); try file("scan.tif"); try file("a.jpg")
        settings.addFolder(root.path + "/unplugged")
        settings.addFolder(root.path)
        for _ in 0..<2 {
            engine.startSync()
            repeat { try await Task.sleep(for: .milliseconds(50)) } while engine.progress.running
            let text = engine.lastSyncSummary ?? ""
            XCTAssertTrue(text.contains("\"unplugged\" is not there"), text)
            XCTAssertTrue(text.contains("2 photo(s) or video(s) in formats"), text)
        }
        XCTAssertEqual(server.requests("/api/upload"), 1)
    }

    func testOverlappingChecksDoNotBlockLaterOnes() async throws { // MAC-17
        for i in 0..<60 { try file("n\(i).jpg", bytes: 2_000) }
        try await sync()
        let items = engine.backedUpItems
        async let deleting = engine.verifyAndDelete(Array(items.prefix(5)))
        while engine.deleteStatus == nil { await Task.yield() }
        do {
            _ = try await engine.verifyOnServer(items)
            XCTFail("a second check must be refused")
        } catch {}
        let res = await deleting
        XCTAssertEqual(res.deletedCount, 5, res.message)
        XCTAssertNil(engine.deleteStatus)
    }

    func testASyncThatReachesTheServerEndsOffline() async throws { // MAC-22
        let up = settings.serverURL
        settings.serverURL = "http://127.0.0.1:9" // nothing listens there
        await engine.refreshServerAndAuth()
        XCTAssertEqual(engine.serverHealthy, false)
        settings.serverURL = up
        try file("a.jpg")
        try await sync()
        XCTAssertEqual(engine.progress.uploaded, 1, "\(engine.logs)")
        XCTAssertEqual(engine.serverHealthy, true)
        XCTAssertTrue(engine.serverInfoText.hasPrefix("Connected"), engine.serverInfoText)
        server.stop()
        for path in [[], ["new.jpg"]] { // with nothing to send, and with a new file
            for name in path { try file(name) }
            try await sync()
            XCTAssertEqual(engine.serverHealthy, false)
            XCTAssertEqual(engine.lastSyncSummary, "Not synced: the server does not answer")
        }
    }

    func testACancelledCheckDoesNotMeanOffline() async throws { // MAC-22
        await engine.refreshServerStatus()
        XCTAssertEqual(engine.serverHealthy, true)
        let check = Task { await engine.refreshServerStatus() } // closing the window cancels it
        check.cancel()
        await check.value
        XCTAssertEqual(engine.serverHealthy, true, engine.serverInfoText)
        XCTAssertNotNil(engine.authState)
        engine.startSync()
        engine.stopSync()
        for _ in 0..<250 {
            try await Task.sleep(for: .milliseconds(20))
            if !engine.progress.running { break }
        }
        XCTAssertFalse(engine.progress.running)
        XCTAssertEqual(engine.serverHealthy, true, engine.serverInfoText)
        XCTAssertEqual(engine.lastSyncSummary, "Sync stopped")
    }

    func testAddingAFolderSaysWhatHappenedAndIsBackedUp() async throws { // MAC-23
        try file("a.jpg")
        let first = engine.addFolders([root.path])
        XCTAssertTrue(first.hasPrefix("Added \"\(root.lastPathComponent)\""), first)
        XCTAssertTrue(engine.addFolders([root.path + "/"]).hasPrefix("Already in the list"))
        XCTAssertEqual(settings.watchedFolders, [root.path])
        for _ in 0..<100 where engine.folderSummaries.isEmpty { try await Task.sleep(for: .milliseconds(20)) }
        XCTAssertEqual(engine.folderSummaries.map(\.totalMediaCount), [1])
        engine.startSync()
        repeat { try await Task.sleep(for: .milliseconds(50)) } while engine.progress.running
        XCTAssertEqual(engine.progress.uploaded, 1, "\(engine.logs)")
    }

    func testServerLostInTheMiddleOfASync() async throws { // MAC-10, MAC-19
        for i in 0..<20 { try file("s\(i).jpg", bytes: 3_000_000) }
        settings.watchedFolders = [root.path]
        engine.startSync()
        while engine.progress.uploaded < 2 { await Task.yield() }
        server.stop()
        while engine.progress.running { try await Task.sleep(for: .milliseconds(20)) }
        XCTAssertEqual(engine.progress.failed, 5, "\(engine.logs)")
        XCTAssertTrue(engine.lastSyncSummary?.hasPrefix("Stopped: 5 uploads") == true, engine.lastSyncSummary ?? "")
        XCTAssertEqual(engine.backedUpItems.count, engine.progress.uploaded)
    }

    func testFilesThatAlwaysFailDoNotBlockTheRest() async throws { // MAC-19
        for i in 0..<10 { try file("bad/a\(i).jpg", bytes: 3_000) }
        let good = try file("good/z.jpg", bytes: 2_000)
        engine.uploadFault = { $0.contains("-a") ? ChitraAPIError.http(500, "test") : nil }
        settings.watchedFolders = [root.path + "/bad", root.path + "/good"] // scanned in this order
        for _ in 0..<3 {
            engine.startSync()
            repeat { try await Task.sleep(for: .milliseconds(50)) } while engine.progress.running
        }
        XCTAssertEqual(engine.backedUpItems.map(\.localFilePath), [good.path], "\(engine.logs)")
        engine.uploadFault = nil
        try await sync()
        XCTAssertEqual(engine.backedUpItems.count, 11)
    }

    func testTrashFailureGivesTheReason() throws { // MAC-9
        // The same rule macOS puts on ~/Pictures.
        let a = try file("a.jpg")
        let chmod = try Process.run(URL(fileURLWithPath: "/bin/chmod"), arguments: ["+a", "group:everyone deny delete", a.path])
        chmod.waitUntilExit()
        // The parent must not grant the delete either.
        let parent = try Process.run(URL(fileURLWithPath: "/bin/chmod"), arguments: ["+a", "group:everyone deny delete_child", root.path])
        parent.waitUntilExit()
        defer {
            for path in [a.path, root.path] {
                if let p = try? Process.run(URL(fileURLWithPath: "/bin/chmod"), arguments: ["-N", path]) { p.waitUntilExit() }
            }
        }
        let res = MacMediaSources.trashLocalFiles([a.path: FileStamp(path: a.path)!])
        XCTAssertTrue(res.deletedPaths.isEmpty)
        XCTAssertFalse((res.failed[a.path] ?? "").isEmpty)
        XCTAssertTrue(exists(a))
    }

    func testProtectedFolders() { // MAC-3
        let home = fm.homeDirectoryForCurrentUser.path
        for path in ["/", "/Users", home, home + "/Pictures", home + "/Desktop/"] {
            XCTAssertTrue(MacMediaSources.isProtectedFolder(path), path)
        }
        XCTAssertFalse(MacMediaSources.isProtectedFolder(home + "/Pictures/osmo DJI"))
        XCTAssertFalse(MacMediaSources.isProtectedFolder(root.path))
    }

    func testPhotosItemsWithUnsyncedPartsAreKept() { // MAC-7
        XCTAssertNil(MacMediaSources.unsyncedParts([.photo]))
        XCTAssertNil(MacMediaSources.unsyncedParts([.video]))
        XCTAssertNil(MacMediaSources.unsyncedParts([.fullSizePhoto])) // the part that was uploaded
        XCTAssertNotNil(MacMediaSources.unsyncedParts([.photo, .pairedVideo]))
        XCTAssertNotNil(MacMediaSources.unsyncedParts([.photo, .alternatePhoto]))
        XCTAssertNotNil(MacMediaSources.unsyncedParts([.photo, .adjustmentData, .fullSizePhoto]))
        XCTAssertNotNil(MacMediaSources.unsyncedParts([.video, .fullSizeVideo]))
    }
}
