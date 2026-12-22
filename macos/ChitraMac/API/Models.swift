import Foundation

struct HealthResp: Decodable {
    let ok: Bool
    let itemsIndexed: Int
    let clipIndexed: Int?
    let mediaRoot: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case itemsIndexed = "items_indexed"
        case clipIndexed = "clip_indexed"
        case mediaRoot = "media_root"
    }
}

struct User: Decodable, Equatable {
    let id: Int
    let name: String
    let role: String
}

struct AuthState: Decodable {
    let authRequired: Bool
    let user: User?
    let unlocked: Bool
    let canDelete: Bool?

    enum CodingKeys: String, CodingKey {
        case authRequired = "auth_required"
        case user
        case unlocked
        case canDelete = "can_delete"
    }
}

struct LoginResp: Decodable {
    let ok: Bool
    let token: String
    let user: User
}

struct MediaItem: Decodable, Identifiable, Hashable {
    let id: String
    let name: String
    let kind: String
    let ext: String
    let size: Int64?
    let takenAt: Double?
    let width: Int?
    let height: Int?
    let album: String?
    let editVersion: Int?

    enum CodingKeys: String, CodingKey {
        case id, name, kind, ext, size, width, height, album
        case takenAt = "taken_at"
        case editVersion = "edit_version"
    }
}

struct MediaPage: Decodable {
    let items: [MediaItem]
    let total: Int
    let page: Int
    let perPage: Int

    enum CodingKeys: String, CodingKey {
        case items, total, page
        case perPage = "per_page"
    }
}

struct CheckFileEntry: Encodable {
    let name: String
    let size: Int64
    let hash: String?
}

struct CheckRequestBody: Encodable {
    let files: [CheckFileEntry]
}

struct CheckResp: Decodable {
    let ok: Bool
    let exists: [Bool]
}

struct UploadedItemResp: Decodable {
    let id: String?
    let name: String
    let indexed: Bool
    let duplicate: Bool?
    let reason: String?
}

struct UploadResp: Decodable {
    let ok: Bool
    let count: Int
    let items: [UploadedItemResp]
}

enum Urls {
    static func base(_ raw: String) -> String {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.hasSuffix("/") ? trimmed : trimmed + "/"
    }

    static func thumb(_ serverURL: String, _ id: String, version: Int? = nil, w: Int = 320) -> URL? {
        var qs = ["w=\(w)"]
        if let v = version { qs.append("v=\(v)") }
        return URL(string: "\(base(serverURL))api/media/\(id)/thumb?\(qs.joined(separator: "&"))")
    }
}
