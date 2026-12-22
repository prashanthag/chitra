import Foundation
import SQLite3

struct BackedUpRecord: Identifiable, Hashable {
    let sourceKey: String      // "photos:<localId>" or "file:<path>"
    let sourceKind: String     // "photos" | "folder"
    let serverURL: String
    let serverId: String?
    let fileName: String
    let folderName: String
    let size: Int64
    let contentHash: String?
    let mediaKind: String      // "photo" | "video"
    let backedUpAt: Double
    let deletedLocally: Bool

    var id: String { sourceKey }

    var photosLocalIdentifier: String? {
        sourceKind == "photos" ? String(sourceKey.dropFirst("photos:".count)) : nil
    }

    var localFilePath: String? {
        sourceKind == "folder" ? String(sourceKey.dropFirst("file:".count)) : nil
    }
}

/// Persistent SQLite ledger recording every backed-up photo/video per server URL.
final class SyncLedger {
    static let shared = SyncLedger()

    private let queue = DispatchQueue(label: "com.buildapp.photos.mac.ledger")
    private var db: OpaquePointer?

    init(path: String? = nil) {
        let dbPath: String
        if let path {
            dbPath = path
        } else {
            let appSup = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first!
                .appendingPathComponent("ChitraMac", isDirectory: true)
            try? FileManager.default.createDirectory(at: appSup, withIntermediateDirectories: true)
            dbPath = appSup.appendingPathComponent("ledger.sqlite3").path
        }
        var handle: OpaquePointer?
        if sqlite3_open(dbPath, &handle) == SQLITE_OK {
            db = handle
            exec("PRAGMA journal_mode=WAL;")
            exec("PRAGMA synchronous=NORMAL;")
            exec("PRAGMA busy_timeout=10000;")
            exec("""
                CREATE TABLE IF NOT EXISTS synced_items (
                    source_key TEXT NOT NULL,
                    server_url TEXT NOT NULL,
                    source_kind TEXT NOT NULL,
                    server_id TEXT,
                    file_name TEXT NOT NULL,
                    folder_name TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    content_hash TEXT,
                    media_kind TEXT NOT NULL,
                    backed_up_at REAL NOT NULL,
                    deleted_locally INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (source_key, server_url)
                );
                CREATE INDEX IF NOT EXISTS idx_synced_server ON synced_items(server_url, deleted_locally);
                """)
            // Fails harmlessly when the column is already there.
            exec("ALTER TABLE synced_items ADD COLUMN modified REAL;")
        } else if let handle {
            sqlite3_close(handle)
        }
    }

    deinit {
        if let db { sqlite3_close(db) }
    }

    private func exec(_ sql: String) {
        guard let db else { return }
        sqlite3_exec(db, sql, nil, nil, nil)
    }

    struct SyncedState {
        let size: Int64
        /// The file's modification time; nil in rows from older versions and for Photos items.
        let modified: Double?
    }

    /// Size and modification time recorded for every backed-up item not deleted from this Mac. An item
    /// marked deleted that turns up again (restored from Trash, or a new file
    /// with the same name) is left out, so sync checks it afresh.
    func syncedStates(for serverURL: String) -> [String: SyncedState] {
        queue.sync {
            guard let db else { return [:] }
            var stmt: OpaquePointer?
            defer { sqlite3_finalize(stmt) }
            guard sqlite3_prepare_v2(db, "SELECT source_key, size, modified FROM synced_items WHERE server_url = ? AND deleted_locally = 0", -1, &stmt, nil) == SQLITE_OK else {
                return [:]
            }
            sqlite3_bind_text(stmt, 1, Urls.base(serverURL), -1, unsafeBitCast(-1, to: sqlite3_destructor_type.self))
            var out: [String: SyncedState] = [:]
            while sqlite3_step(stmt) == SQLITE_ROW {
                if let c = sqlite3_column_text(stmt, 0) {
                    out[String(cString: c)] = SyncedState(
                        size: sqlite3_column_int64(stmt, 1),
                        modified: sqlite3_column_type(stmt, 2) == SQLITE_NULL ? nil : sqlite3_column_double(stmt, 2)
                    )
                }
            }
            return out
        }
    }

    func recordBackedUp(
        sourceKey: String,
        sourceKind: String,
        serverURL: String,
        serverId: String?,
        fileName: String,
        folderName: String,
        size: Int64,
        contentHash: String?,
        mediaKind: String,
        modified: Double? = nil
    ) {
        queue.sync {
            guard let db else { return }
            let norm = Urls.base(serverURL)
            let sql = """
                INSERT OR REPLACE INTO synced_items
                (source_key, server_url, source_kind, server_id, file_name, folder_name, size, content_hash, media_kind, backed_up_at, modified, deleted_locally)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,0)
                """
            var stmt: OpaquePointer?
            defer { sqlite3_finalize(stmt) }
            guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK else { return }
            let transient = unsafeBitCast(-1, to: sqlite3_destructor_type.self)
            sqlite3_bind_text(stmt, 1, sourceKey, -1, transient)
            sqlite3_bind_text(stmt, 2, norm, -1, transient)
            sqlite3_bind_text(stmt, 3, sourceKind, -1, transient)
            if let serverId { sqlite3_bind_text(stmt, 4, serverId, -1, transient) } else { sqlite3_bind_null(stmt, 4) }
            sqlite3_bind_text(stmt, 5, fileName, -1, transient)
            sqlite3_bind_text(stmt, 6, folderName, -1, transient)
            sqlite3_bind_int64(stmt, 7, size)
            if let contentHash { sqlite3_bind_text(stmt, 8, contentHash, -1, transient) } else { sqlite3_bind_null(stmt, 8) }
            sqlite3_bind_text(stmt, 9, mediaKind, -1, transient)
            sqlite3_bind_double(stmt, 10, Date().timeIntervalSince1970)
            if let modified { sqlite3_bind_double(stmt, 11, modified) } else { sqlite3_bind_null(stmt, 11) }
            sqlite3_step(stmt)
        }
    }

    func markDeletedLocally(sourceKeys: [String], serverURL: String) {
        updateEach(sourceKeys, serverURL, "UPDATE synced_items SET deleted_locally = 1 WHERE source_key = ? AND server_url = ?")
    }

    /// Items the server turned out not to have: the next sync sends them again.
    func forget(sourceKeys: [String], serverURL: String) {
        updateEach(sourceKeys, serverURL, "DELETE FROM synced_items WHERE source_key = ? AND server_url = ?")
    }

    private func updateEach(_ sourceKeys: [String], _ serverURL: String, _ sql: String) {
        guard !sourceKeys.isEmpty else { return }
        queue.sync {
            guard let db else { return }
            let norm = Urls.base(serverURL)
            let transient = unsafeBitCast(-1, to: sqlite3_destructor_type.self)
            exec("BEGIN TRANSACTION;")
            var stmt: OpaquePointer?
            if sqlite3_prepare_v2(
                db, sql, -1, &stmt, nil
            ) == SQLITE_OK {
                for key in sourceKeys {
                    sqlite3_reset(stmt)
                    sqlite3_bind_text(stmt, 1, key, -1, transient)
                    sqlite3_bind_text(stmt, 2, norm, -1, transient)
                    sqlite3_step(stmt)
                }
                sqlite3_finalize(stmt)
            }
            exec("COMMIT;")
        }
    }

    func deletableRecords(for serverURL: String) -> [BackedUpRecord] {
        queue.sync {
            guard let db else { return [] }
            let norm = Urls.base(serverURL)
            let sql = """
                SELECT source_key, source_kind, server_url, server_id, file_name, folder_name,
                       size, content_hash, media_kind, backed_up_at, deleted_locally
                FROM synced_items
                WHERE server_url = ? AND deleted_locally = 0
                ORDER BY backed_up_at DESC
                """
            var stmt: OpaquePointer?
            defer { sqlite3_finalize(stmt) }
            guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK else { return [] }
            let transient = unsafeBitCast(-1, to: sqlite3_destructor_type.self)
            sqlite3_bind_text(stmt, 1, norm, -1, transient)
            var out: [BackedUpRecord] = []
            while sqlite3_step(stmt) == SQLITE_ROW {
                func colStr(_ i: Int32) -> String {
                    sqlite3_column_text(stmt, i).map { String(cString: $0) } ?? ""
                }
                let sid = sqlite3_column_text(stmt, 3).map { String(cString: $0) }
                let chash = sqlite3_column_text(stmt, 7).map { String(cString: $0) }
                out.append(BackedUpRecord(
                    sourceKey: colStr(0),
                    sourceKind: colStr(1),
                    serverURL: colStr(2),
                    serverId: sid,
                    fileName: colStr(4),
                    folderName: colStr(5),
                    size: sqlite3_column_int64(stmt, 6),
                    contentHash: chash,
                    mediaKind: colStr(8),
                    backedUpAt: sqlite3_column_double(stmt, 9),
                    deletedLocally: sqlite3_column_int(stmt, 10) != 0
                ))
            }
            return out
        }
    }

    func count(for serverURL: String) -> Int {
        queue.sync {
            guard let db else { return 0 }
            let norm = Urls.base(serverURL)
            var stmt: OpaquePointer?
            defer { sqlite3_finalize(stmt) }
            guard sqlite3_prepare_v2(db, "SELECT COUNT(*) FROM synced_items WHERE server_url = ?", -1, &stmt, nil) == SQLITE_OK else {
                return 0
            }
            sqlite3_bind_text(stmt, 1, norm, -1, unsafeBitCast(-1, to: sqlite3_destructor_type.self))
            return sqlite3_step(stmt) == SQLITE_ROW ? Int(sqlite3_column_int(stmt, 0)) : 0
        }
    }

    func clear(for serverURL: String) {
        queue.sync {
            guard let db else { return }
            let norm = Urls.base(serverURL)
            var stmt: OpaquePointer?
            defer { sqlite3_finalize(stmt) }
            guard sqlite3_prepare_v2(db, "DELETE FROM synced_items WHERE server_url = ?", -1, &stmt, nil) == SQLITE_OK else { return }
            sqlite3_bind_text(stmt, 1, norm, -1, unsafeBitCast(-1, to: sqlite3_destructor_type.self))
            sqlite3_step(stmt)
        }
    }
}
