import XCTest
@testable import Chitra

/// Every response the app decodes, exactly as the server sent it
/// (contracts/, recorded by server/tests/integration/test_contracts.py),
/// decoded with the app's own models and the same plain JSONDecoder
/// PhotoAPI uses.
final class ContractTests: XCTestCase {

    static var contracts: URL {
        if let dir = ProcessInfo.processInfo.environment["CONTRACTS_DIR"] {
            return URL(fileURLWithPath: dir)
        }
        // ios/ChitraTests/ContractTests.swift -> <repo>/contracts
        return URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("contracts")
    }

    static func fixture(_ name: String) throws -> Data {
        try Data(contentsOf: contracts.appendingPathComponent("\(name).json"))
    }

    private func decode<T: Decodable>(_ type: T.Type, _ name: String, file: StaticString = #filePath, line: UInt = #line) throws -> T {
        do {
            return try JSONDecoder().decode(T.self, from: try Self.fixture(name))
        } catch {
            XCTFail("\(name) does not decode as \(T.self): \(error)", file: file, line: line)
            throw error
        }
    }

    // REQ-IOS-016 REQ-HEALTH-001 REQ-AUTH-003 REQ-AUTH-008
    func testHealthAndAccounts() throws {
        XCTAssertGreaterThan(try decode(Health.self, "health").itemsIndexed, 0)
        let open = try decode(AuthState.self, "auth_state_open")
        XCTAssertFalse(open.authRequired)
        XCTAssertNil(open.user)
        XCTAssertTrue(try decode(AuthState.self, "auth_state_admin").user?.isAdmin ?? false)
        XCTAssertFalse(try decode(AuthState.self, "auth_state_member").canDelete)
        XCTAssertEqual(60, try decode(AuthState.self, "auth_state_member").unlockIdleSeconds)
        XCTAssertGreaterThanOrEqual(try decode(LoginResp.self, "login").token.count, 32)
        XCTAssertTrue(try decode([User].self, "users").contains { $0.isAdmin })
        XCTAssertEqual("member", try decode(UserResp.self, "create_user").user.role)
        XCTAssertTrue(try decode(OkResp.self, "logout").ok)
    }

    // REQ-IOS-016 REQ-LOCK-001 REQ-LOCK-009
    func testLockedFolder() throws {
        XCTAssertEqual(1, try decode(LockResp.self, "lock_media").locked)
        XCTAssertEqual(1, try decode(LockResp.self, "unlock_media").unlocked)
        _ = try decode(LockResp.self, "folder_lock")
        let sealed = try decode([UserAlbum].self, "user_albums_sealed").filter { $0.locked }
        XCTAssertEqual(1, sealed.count)
        XCTAssertTrue(sealed[0].sealed)
        XCTAssertNil(sealed[0].cover)
        XCTAssertFalse(try decode([UserAlbum].self, "user_albums_unsealed").first { $0.locked }!.sealed)
        XCTAssertFalse(try decode(MediaPage.self, "media_page_locked").items.isEmpty)
    }

    // REQ-IOS-016 REQ-FEED-007 REQ-META-009
    func testMediaPagesAndDetail() throws {
        for name in ["media_page", "media_page_dated", "media_page_uploads", "media_page_empty", "search_semantic"] {
            let page = try decode(MediaPage.self, name)
            XCTAssertEqual(page.items.count, min(page.total, page.items.count), name)
        }
        let items = try decode(MediaPage.self, "media_page").items
        XCTAssertFalse(items.isEmpty)
        XCTAssertTrue(items.contains { $0.takenAt == nil })
        XCTAssertTrue(items.contains { $0.isVideo })
        let photo = try decode(MediaItem.self, "media_detail_photo")
        XCTAssertEqual("Bengaluru, Karnataka, IN", photo.place)
        XCTAssertEqual("f/1.8", photo.exposure?["aperture"])
        XCTAssertNotNil(try decode(MediaItem.self, "media_detail_video").video?["duration"])
        XCTAssertNil(try decode(MediaItem.self, "media_detail_broken_video").width)
    }

    // REQ-IOS-016 REQ-ALB-001 REQ-UALB-001 REQ-TL-001 REQ-MEM-001 REQ-PEOPLE-001 REQ-MAP-001
    func testCollections() throws {
        XCTAssertTrue(try decode([Album].self, "albums").contains { $0.album == "Scans" })
        XCTAssertEqual("Trip", try decode(UserAlbumResp.self, "user_album_create").album.name)
        XCTAssertFalse(try decode([MediaItem].self, "user_album_media").isEmpty)
        XCTAssertTrue(try decode(AlbumShareResp.self, "user_album_share").url.hasPrefix("/s/a/"))
        XCTAssertEqual(true, try decode([UserAlbum].self, "user_albums_contains").first?.contains)
        XCTAssertFalse(try decode([TimelineBucket].self, "timeline").isEmpty)
        XCTAssertFalse(try decode(Memories.self, "memories").groups.isEmpty)
        XCTAssertTrue(try decode([Cluster].self, "clusters").contains { $0.name == nil })
        _ = try decode([MediaItem].self, "cluster_media")
        XCTAssertGreaterThan(try decode(FacesStatus.self, "faces_status").clusters, 0)
        XCTAssertEqual("Ravi", try decode([Person].self, "persons").first?.name)
        XCTAssertFalse(try decode([LocationItem].self, "locations").isEmpty)
    }

    // REQ-IOS-016 REQ-FAV-001 REQ-EDIT-003 REQ-SHARE-001 REQ-SCAN-001
    func testItemActions() throws {
        XCTAssertTrue(try decode(FavoriteResp.self, "favorite").favorite)
        XCTAssertEqual(1, try decode([String: JSONValue].self, "rotate")["edit_version"]?.intValue)
        for name in ["trash", "restore", "archive", "edit", "rescan", "batch_count", "move", "cluster_merge"] {
            _ = try decode([String: JSONValue].self, name)
        }
        XCTAssertFalse(try decode(ShareResp.self, "share").token.isEmpty)
    }

    // REQ-IOS-016 (assumed): one malformed row must not silently empty a page.
    func testOneBadRowDoesNotEmptyThePage() throws {
        let json = #"{"page":1,"per_page":80,"total":2,"items":[{"id":"a","name":"ok.jpg","kind":"photo","ext":".jpg"},{"name":"no-id.jpg"}]}"#
        let page = try JSONDecoder().decode(MediaPage.self, from: Data(json.utf8))
        XCTAssertEqual(["a"], page.items.map(\.id))
    }
}
