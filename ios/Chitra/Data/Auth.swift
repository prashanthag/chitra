import Foundation
#if canImport(Security)
import Security
#endif

/// The session token every request carries, readable from any thread: the
/// JSON API, the image loader, the video player, the uploader and the share
/// downloader all go through here. This is the plumbing the Android client's
/// `Auth.interceptor` does; the UI-facing state lives in `AuthSession`.
enum Auth {
    private static let key = "session_token"
    private static let service = "com.buildapp.photos.auth"
    private static let originKey = "session_origin"
    /// The address the app uses until another is typed in Settings.
    static let defaultServer = "http://192.168.68.74:8000"
    private static let lock = NSLock()
    private static var stored: String? = loadInitialToken()
    private static var storedOrigin: String? = UserDefaults.standard.string(forKey: originKey)

    static var token: String? {
        get {
            lock.lock(); defer { lock.unlock() }
            return stored
        }
        set {
            lock.lock(); stored = newValue; lock.unlock()
            persistToken(newValue)
            // Always drop any cached session cookie from the shared jar so
            // logout or account/server switches never leave a stale cookie
            // authenticating subsequent requests.
            clearSessionCookies()
        }
    }

    private static func loadInitialToken() -> String? {
        #if os(iOS)
        if let kc = readKeychain() {
            // Remove any legacy plaintext UserDefaults copy.
            UserDefaults.standard.removeObject(forKey: key)
            return kc
        }
        if let legacy = UserDefaults.standard.string(forKey: key) {
            if writeKeychain(legacy) { UserDefaults.standard.removeObject(forKey: key) }
            return legacy
        }
        return nil
        #else
        return UserDefaults.standard.string(forKey: key)
        #endif
    }

    private static func persistToken(_ value: String?) {
        #if os(iOS)
        UserDefaults.standard.removeObject(forKey: key)
        if let value { writeKeychain(value) } else { deleteKeychain() }
        #else
        if let value { UserDefaults.standard.set(value, forKey: key) }
        else { UserDefaults.standard.removeObject(forKey: key) }
        #endif
    }

    #if os(iOS)
    private static func readKeychain() -> String? {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: key,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne,
        ]
        var result: AnyObject?
        guard SecItemCopyMatching(query as CFDictionary, &result) == errSecSuccess,
              let data = result as? Data
        else { return nil }
        return String(data: data, encoding: .utf8)
    }

    @discardableResult
    private static func writeKeychain(_ value: String) -> Bool {
        let data = Data(value.utf8)
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: key,
        ]
        let attrs: [String: Any] = [
            kSecValueData as String: data,
            kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly,
        ]
        let status = SecItemUpdate(query as CFDictionary, attrs as CFDictionary)
        if status == errSecItemNotFound {
            var addQuery = query
            addQuery[kSecValueData as String] = data
            addQuery[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
            return SecItemAdd(addQuery as CFDictionary, nil) == errSecSuccess
        }
        return status == errSecSuccess
    }

    private static func deleteKeychain() {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: key,
        ]
        SecItemDelete(query as CFDictionary)
    }
    #endif

    /// Whether a 401 for this path (with its query) means that the Locked folder
    /// wants its password, rather than that the session has ended.
    static func isLockedContent(_ path: String) -> Bool {
        path.contains("locked=1") || path.contains("/api/user_albums/") || path.hasPrefix("/api/media/unlock")
    }

    /// The server address that issued `token`. The token goes there and
    /// nowhere else: a mistyped or hostile address in Settings must never
    /// receive a session. A session saved before this existed belongs to the
    /// address configured at the time.
    static var origin: String? {
        get {
            lock.lock(); defer { lock.unlock() }
            return storedOrigin ?? UserDefaults.standard.string(forKey: "server_url") ?? defaultServer
        }
        set {
            lock.lock(); storedOrigin = newValue; lock.unlock()
            if let newValue { UserDefaults.standard.set(newValue, forKey: originKey) }
            else { UserDefaults.standard.removeObject(forKey: originKey) }
        }
    }

    /// "scheme://host:port" of an address as typed ("nas:8000" means http).
    static func endpoint(_ address: String?) -> String? {
        guard var s = address?.trimmingCharacters(in: .whitespacesAndNewlines), !s.isEmpty else { return nil }
        if !s.contains("://") { s = "http://" + s }
        guard let url = URL(string: s), let scheme = url.scheme?.lowercased(),
              let host = url.host?.lowercased() else { return nil }
        return "\(scheme)://\(host):\(url.port ?? (scheme == "https" ? 443 : 80))"
    }

    /// Whether `url` is on the server that issued the token.
    static func isIssuer(_ url: URL?) -> Bool {
        guard let url, let mine = endpoint(origin) else { return false }
        return endpoint(url.absoluteString) == mine
    }

    /// `Authorization: Bearer <token>` on requests to the issuing server;
    /// nothing otherwise, so an open server (no accounts yet) and every other
    /// host see plain requests.
    static func apply(to request: inout URLRequest) {
        if let token, isIssuer(request.url) {
            request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        }
    }

    /// The same header as a dictionary, for AVURLAsset.
    static func headers(for url: URL) -> [String: String] {
        guard let token, isIssuer(url) else { return [:] }
        return ["Authorization": "Bearer \(token)"]
    }

    /// Settings is about to save a new server address: a session issued by
    /// another server is dropped rather than sent there.
    static func serverChanged(to address: String) {
        if token != nil, endpoint(address) != endpoint(origin) {
            token = nil
            origin = nil
        }
    }

    /// The name the server gives its session cookie.
    static let cookieName = "chitra_session"

    static func clearSessionCookies() {
        let storage = HTTPCookieStorage.shared
        for cookie in storage.cookies ?? [] where cookie.name == cookieName {
            storage.deleteCookie(cookie)
        }
    }

    /**
     The session as a cookie for `server`.

     AVFoundation drops custom request headers when it follows a redirect, and
     playback always redirects: /play answers 302 to either the original file
     or the live transcode. The header authenticated the /play call and then
     the /full that followed came back 401, so nothing ever played. A cookie
     survives the hop, and the server reads the session from a cookie as
     happily as from the header — it is what the web client uses.
     */
    static func cookies(for server: String) -> [HTTPCookie] {
        guard let token, isIssuer(URL(string: server)),
              let comps = URLComponents(string: server),
              let host = comps.host
        else { return [] }
        var props: [HTTPCookiePropertyKey: Any] = [
            .name: cookieName,
            .value: token,
            .domain: host,
            .path: "/",
            .expires: Date(timeIntervalSinceNow: 365 * 24 * 3600),
        ]
        if comps.scheme?.lowercased() == "https" {
            props[.secure] = "TRUE"
        }
        let cookie = HTTPCookie(properties: props)
        return [cookie].compactMap { $0 }
    }
}
