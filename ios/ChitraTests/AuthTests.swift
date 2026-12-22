import XCTest
@testable import Chitra

final class AuthTests: XCTestCase {

    // REQ-IOS-016 REQ-AUTH-003 REQ-LOCK-009
    func testAuthStateDecodesServerFieldsAndDefaults() throws {
        let full = """
        {"auth_required": true, "user": {"id": 1, "name": "prash", "role": "admin"},
         "unlocked": false, "unlock_idle_seconds": 60, "can_delete": true}
        """
        let state = try JSONDecoder().decode(AuthState.self, from: Data(full.utf8))
        XCTAssertTrue(state.authRequired)
        XCTAssertEqual("prash", state.user?.name)
        XCTAssertTrue(state.user?.isAdmin ?? false)
        XCTAssertTrue(state.canDelete)
        XCTAssertEqual(60, state.unlockIdleSeconds)

        // A member on an older server: no can_delete field means "may delete"
        // (the server enforces either way); no user means signed out.
        let sparse = try JSONDecoder().decode(AuthState.self, from: Data(#"{"auth_required": false}"#.utf8))
        XCTAssertFalse(sparse.authRequired)
        XCTAssertNil(sparse.user)
        XCTAssertTrue(sparse.canDelete)

        let member = try JSONDecoder().decode(
            AuthState.self,
            from: Data(#"{"auth_required": true, "user": {"id": 5, "name": "ina", "role": "member"}, "can_delete": false}"#.utf8))
        XCTAssertFalse(member.canDelete)
        XCTAssertFalse(member.user?.isAdmin ?? true)
    }

    // REQ-IOS-016 REQ-AUTH-003 REQ-LOCK-009
    func testUserAlbumDecodesLockedAndSealedAsBoolOrInt() throws {
        let sealed = try JSONDecoder().decode(
            UserAlbum.self, from: Data(#"{"id": 2, "name": "Mun", "count": 3, "locked": true, "sealed": true, "cover": null}"#.utf8))
        XCTAssertTrue(sealed.locked)
        XCTAssertTrue(sealed.sealed)
        XCTAssertNil(sealed.cover)

        let numeric = try JSONDecoder().decode(
            UserAlbum.self, from: Data(#"{"id": 3, "name": "hm", "locked": 1, "sealed": 0}"#.utf8))
        XCTAssertTrue(numeric.locked)
        XCTAssertFalse(numeric.sealed)

        let plain = try JSONDecoder().decode(UserAlbum.self, from: Data(#"{"id": 4, "name": "Trip"}"#.utf8))
        XCTAssertFalse(plain.locked)
        XCTAssertFalse(plain.sealed)
    }

    // REQ-IOS-016 REQ-AUTH-003 REQ-LOCK-009
    func testBearerHeaderFollowsTheStoredToken() {
        let before = Auth.token
        defer { Auth.token = before }

        // The raw stored origin: the getter falls back to the server address,
        // and writing that back would store an origin that was never set.
        let beforeOrigin = UserDefaults.standard.string(forKey: "session_origin")
        defer { Auth.origin = beforeOrigin }
        let url = URL(string: "http://h:1/api/media")!
        Auth.origin = "http://h:1"
        Auth.token = nil
        var anonymous = URLRequest(url: url)
        Auth.apply(to: &anonymous)
        XCTAssertNil(anonymous.value(forHTTPHeaderField: "Authorization"))
        XCTAssertTrue(Auth.headers(for: url).isEmpty)

        Auth.token = "abc123"
        var signedIn = URLRequest(url: url)
        Auth.apply(to: &signedIn)
        XCTAssertEqual("Bearer abc123", signedIn.value(forHTTPHeaderField: "Authorization"))
        XCTAssertEqual(["Authorization": "Bearer abc123"], Auth.headers(for: url))
    }

    // REQ-IOS-015: the session goes only to the server that issued it (the
    // configured one); a request to any other host carries no token.
    func testTheTokenGoesOnlyToTheServerThatIssuedIt() {
        let before = (Auth.token, UserDefaults.standard.string(forKey: "server_url"),
                      UserDefaults.standard.string(forKey: "session_origin"))
        defer {
            Auth.token = before.0
            UserDefaults.standard.set(before.1, forKey: "server_url")
            Auth.origin = before.2
        }
        Auth.origin = nil                  // a session saved before origins were recorded
        UserDefaults.standard.set("http://h:1", forKey: "server_url")
        Auth.token = "abc123"
        var other = URLRequest(url: URL(string: "http://elsewhere:9/api/health")!)
        Auth.apply(to: &other)
        XCTAssertNil(other.value(forHTTPHeaderField: "Authorization"))
        var mine = URLRequest(url: URL(string: "http://h:1/api/health")!)
        Auth.apply(to: &mine)
        XCTAssertEqual("Bearer abc123", mine.value(forHTTPHeaderField: "Authorization"))
    }

    // REQ-IOS-015: an older install that never changed the default address
    // has no saved address at all; its session must survive the update.
    func testAnOldSessionOnTheDefaultAddressIsStillSent() {
        let before = (Auth.token, UserDefaults.standard.string(forKey: "server_url"),
                      UserDefaults.standard.string(forKey: "session_origin"))
        defer {
            Auth.token = before.0
            UserDefaults.standard.set(before.1, forKey: "server_url")
            Auth.origin = before.2
        }
        Auth.origin = nil
        UserDefaults.standard.removeObject(forKey: "server_url")
        Auth.token = "abc123"
        XCTAssertFalse(Auth.headers(for: URL(string: Auth.defaultServer + "/api/media")!).isEmpty)
        XCTAssertTrue(Auth.headers(for: URL(string: "http://elsewhere:9/api/media")!).isEmpty)
    }

    // REQ-IOS-015: saving another address drops the session; saving the same
    // server in another spelling keeps it.
    func testChangingTheServerDropsTheSession() {
        let before = (Auth.token, UserDefaults.standard.string(forKey: "session_origin"))
        defer { Auth.token = before.0; Auth.origin = before.1 }
        Auth.origin = "http://nas:8000"
        Auth.token = "abc123"
        Auth.serverChanged(to: " nas:8000 ")
        XCTAssertEqual("abc123", Auth.token)
        Auth.serverChanged(to: "http://other:8000")
        XCTAssertNil(Auth.token)
        XCTAssertTrue(Auth.headers(for: URL(string: "http://nas:8000/api/media")!).isEmpty)
        XCTAssertEqual("https://h:443", Auth.endpoint("https://H/x"))
        XCTAssertNil(Auth.endpoint("  "))
    }

    func testLockedContentIsToldFromAnEndedSession() {
        XCTAssertTrue(Auth.isLockedContent("/api/media?locked=1&page=2"))
        XCTAssertFalse(Auth.isLockedContent("/api/media?page=2"))
        XCTAssertFalse(Auth.isLockedContent("/api/locked/unlock"))
    }
}
