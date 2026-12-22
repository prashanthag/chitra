import XCTest
@testable import ChitraMac

final class SyncLogicTests: XCTestCase {
    /// MAC-1. Expected values come from the server's quick_hash (the same
    /// vectors as server/tests/test_api.py), never from ContentHash itself.
    func testContentHashMatchesServerQuickHash() throws {
        let big = Data((0..<400_000).map { UInt8($0 % 251) })
        let vectors: [(Data, String)] = [
            (Data("hello chitra".utf8), "a5c35e5d848a9c891a479ebaeb7083b71e8bee487416b56f2333dca466e9f7e6"),
            (Data((0..<3_000_000).map { UInt8($0 % 251) }), "c0cf07b6c7a6aeb7bf336a2af9c5dc04364500e6a65b1249eb5b2e78be8ccf3e"),
            (big, "f65b84e7eb65b23b066576aeed8b38b654a574c7d7bbc7166a0b235988dc21bb"),
        ]
        for (data, expected) in vectors {
            let url = FileManager.default.temporaryDirectory.appendingPathComponent("hash-\(UUID().uuidString).bin")
            try data.write(to: url)
            defer { try? FileManager.default.removeItem(at: url) }
            let (hash, size) = try ContentHash.ofFile(at: url)
            XCTAssertEqual(size, Int64(data.count))
            XCTAssertEqual(hash, expected)

            // Apple Photos hands the same bytes over in chunks of any size.
            for step in [1_000, 65_536, 262_144, 1_000_000] {
                var streaming = ContentHash.Streaming()
                var at = 0
                while at < data.count {
                    streaming.append(data[at..<min(at + step, data.count)])
                    at += step
                }
                XCTAssertEqual(streaming.finalize().hash, expected, "chunks of \(step)")
            }
        }
    }

    func testSyncLedgerRecordAndMarkDeleted() throws {
        let dbPath = FileManager.default.temporaryDirectory
            .appendingPathComponent("ledger-\(UUID().uuidString).sqlite3").path
        defer { try? FileManager.default.removeItem(atPath: dbPath) }

        let ledger = SyncLedger(path: dbPath)
        let server = "http://192.168.68.86:8000"

        XCTAssertEqual(ledger.count(for: server), 0)
        ledger.recordBackedUp(
            sourceKey: "file:/tmp/photo1.jpg",
            sourceKind: "folder",
            serverURL: server,
            serverId: "abc123",
            fileName: "photo1.jpg",
            folderName: "Pictures",
            size: 4096,
            contentHash: "deadbeef",
            mediaKind: "photo"
        )
        XCTAssertEqual(ledger.count(for: server), 1)
        XCTAssertTrue(ledger.syncedStates(for: server)["file:/tmp/photo1.jpg"]?.size == 4096)

        let deletable = ledger.deletableRecords(for: server)
        XCTAssertEqual(deletable.count, 1)
        XCTAssertEqual(deletable[0].localFilePath, "/tmp/photo1.jpg")
        XCTAssertEqual(deletable[0].size, 4096)

        ledger.markDeletedLocally(sourceKeys: ["file:/tmp/photo1.jpg"], serverURL: server)
        XCTAssertTrue(ledger.deletableRecords(for: server).isEmpty)
        // Still tracked as synced so it isn't forgotten
        XCTAssertEqual(ledger.count(for: server), 1)
    }

    func testSafeTrashMovesFileToTrash() throws {
        let tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("trash-me-\(UUID().uuidString).jpg")
        try Data(repeating: 0x42, count: 2048).write(to: tmp)
        XCTAssertTrue(FileManager.default.fileExists(atPath: tmp.path))

        let res = MacMediaSources.trashLocalFiles([tmp.path: FileStamp(path: tmp.path)!])
        XCTAssertEqual(res.deletedPaths, [tmp.path])
        XCTAssertTrue(res.failed.isEmpty)
        XCTAssertFalse(FileManager.default.fileExists(atPath: tmp.path))
    }

    func testInspectAndTrashFolder() throws {
        let dir = FileManager.default.temporaryDirectory
            .appendingPathComponent("chitra-folder-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        try Data(repeating: 0x11, count: 4096).write(to: dir.appendingPathComponent("a.jpg"))
        try Data(repeating: 0x22, count: 4096).write(to: dir.appendingPathComponent("b.mp4"))
        try Data("notes".utf8).write(to: dir.appendingPathComponent("readme.txt"))

        let insp = MacMediaSources.inspectFolder(at: dir.path)
        XCTAssertEqual(insp.mediaFiles.count, 2)
        XCTAssertEqual(insp.nonMediaCount, 1)
        XCTAssertEqual(insp.totalBytes, 4096 + 4096 + 5)

        try MacMediaSources.trashFolder(at: dir.path)
        XCTAssertFalse(FileManager.default.fileExists(atPath: dir.path))
    }
}
