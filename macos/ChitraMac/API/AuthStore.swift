import Foundation
import Security

/// Thread-safe session token stored in the macOS Keychain.
enum AuthToken {
    private static let service = "com.buildapp.photos.mac.auth"
    private static let account = "session_token"
    private static let lock = NSLock()
    private static var cached: String? = readKeychain()

    static var current: String? {
        get {
            lock.lock(); defer { lock.unlock() }
            return cached
        }
        set {
            lock.lock(); cached = newValue; lock.unlock()
            if let value = newValue { writeKeychain(value) }
            else { deleteKeychain() }
        }
    }

    static func apply(to request: inout URLRequest) {
        if let tok = current {
            request.setValue("Bearer \(tok)", forHTTPHeaderField: "Authorization")
        }
    }

    private static func readKeychain() -> String? {
        // Unit tests must not read or send the user's session.
        if ProcessInfo.processInfo.environment["XCTestConfigurationFilePath"] != nil { return nil }
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne,
        ]
        var result: AnyObject?
        guard SecItemCopyMatching(query as CFDictionary, &result) == errSecSuccess,
              let data = result as? Data
        else { return nil }
        return String(data: data, encoding: .utf8)
    }

    private static func writeKeychain(_ value: String) {
        let data = Data(value.utf8)
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
        let attrs: [String: Any] = [
            kSecValueData as String: data,
            kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly,
        ]
        if SecItemUpdate(query as CFDictionary, attrs as CFDictionary) == errSecItemNotFound {
            var add = query
            add[kSecValueData as String] = data
            add[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
            SecItemAdd(add as CFDictionary, nil)
        }
    }

    private static func deleteKeychain() {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
        SecItemDelete(query as CFDictionary)
    }
}

@MainActor
final class AppSettings: ObservableObject {
    static let shared = AppSettings()
    static let defaultServerURL = "http://192.168.68.74:8000"

    private enum Key {
        static let serverURL = "mac_server_url"
        static let includeVideos = "mac_include_videos"
        static let syncPhotosLibrary = "mac_sync_photos_library"
        static let selectedAlbumIds = "mac_selected_album_ids"
        static let watchedFolders = "mac_watched_folders"
        static let autoSyncMinutes = "mac_auto_sync_minutes"
    }

    private let defaults: UserDefaults

    @Published var serverURL: String {
        didSet { defaults.set(serverURL, forKey: Key.serverURL) }
    }
    @Published var includeVideos: Bool {
        didSet { defaults.set(includeVideos, forKey: Key.includeVideos) }
    }
    @Published var syncPhotosLibrary: Bool {
        didSet { defaults.set(syncPhotosLibrary, forKey: Key.syncPhotosLibrary) }
    }
    /// Empty set means "all photos in Apple Photos Library"; non-empty restricts to chosen albums.
    @Published var selectedAlbumIds: Set<String> {
        didSet { defaults.set(Array(selectedAlbumIds), forKey: Key.selectedAlbumIds) }
    }
    @Published var watchedFolders: [String] {
        didSet { defaults.set(watchedFolders, forKey: Key.watchedFolders) }
    }
    /// 0 = manual only, otherwise interval in minutes (15, 30, 60).
    @Published var autoSyncMinutes: Int {
        didSet { defaults.set(autoSyncMinutes, forKey: Key.autoSyncMinutes) }
    }

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        self.serverURL = defaults.string(forKey: Key.serverURL) ?? Self.defaultServerURL
        self.includeVideos = defaults.object(forKey: Key.includeVideos) as? Bool ?? true
        self.syncPhotosLibrary = defaults.object(forKey: Key.syncPhotosLibrary) as? Bool ?? true
        self.selectedAlbumIds = Set(defaults.stringArray(forKey: Key.selectedAlbumIds) ?? [])
        self.watchedFolders = defaults.stringArray(forKey: Key.watchedFolders) ?? []
        self.autoSyncMinutes = defaults.object(forKey: Key.autoSyncMinutes) as? Int ?? 30
    }

    /// False when the folder is already in the list.
    @discardableResult
    func addFolder(_ path: String) -> Bool {
        let std = (path as NSString).standardizingPath
        guard !watchedFolders.contains(std) else { return false }
        watchedFolders.append(std)
        return true
    }

    func removeFolder(_ path: String) {
        watchedFolders.removeAll { $0 == path }
    }
}
