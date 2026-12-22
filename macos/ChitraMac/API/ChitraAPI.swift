import Foundation

enum ChitraAPIError: LocalizedError {
    case badURL(String)
    case http(Int, String)
    case network(String)

    var errorDescription: String? {
        switch self {
        case .badURL(let s): return "Invalid URL: \(s)"
        case .http(let code, let msg): return "HTTP \(code)\(msg.isEmpty ? "" : ": \(msg)")"
        case .network(let msg): return msg
        }
    }
}

struct ChitraAPI {
    let baseURL: String

    private static let session: URLSession = {
        let cfg = URLSessionConfiguration.default
        cfg.timeoutIntervalForRequest = 30
        cfg.timeoutIntervalForResource = 600
        cfg.waitsForConnectivity = false
        return URLSession(configuration: cfg)
    }()

    private static let uploadSession: URLSession = {
        let cfg = URLSessionConfiguration.default
        cfg.timeoutIntervalForRequest = 300
        // Multi-GB videos can take hours over the internet. A stalled transfer
        // still ends after timeoutIntervalForRequest.
        cfg.timeoutIntervalForResource = 24 * 3600
        return URLSession(configuration: cfg)
    }()

    private static let decoder = JSONDecoder()
    private static let encoder = JSONEncoder()

    init(serverURL: String) {
        self.baseURL = Urls.base(serverURL)
    }

    private func makeRequest(_ path: String, method: String = "GET", body: Data? = nil) throws -> URLRequest {
        guard let url = URL(string: baseURL + path) else { throw ChitraAPIError.badURL(baseURL + path) }
        var req = URLRequest(url: url)
        req.httpMethod = method
        AuthToken.apply(to: &req)
        if let body {
            req.httpBody = body
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        return req
    }

    private func send<T: Decodable>(_ req: URLRequest, as type: T.Type) async throws -> T {
        let (data, resp): (Data, URLResponse)
        do {
            (data, resp) = try await Self.session.data(for: req)
        } catch {
            throw ChitraAPIError.network(error.localizedDescription)
        }
        guard let http = resp as? HTTPURLResponse else {
            throw ChitraAPIError.network("Invalid server response")
        }
        guard (200..<300).contains(http.statusCode) else {
            let msg = String(data: data, encoding: .utf8)?.prefix(160) ?? ""
            throw ChitraAPIError.http(http.statusCode, String(msg))
        }
        return try Self.decoder.decode(T.self, from: data)
    }

    func health() async throws -> HealthResp {
        try await send(try makeRequest("api/health"), as: HealthResp.self)
    }

    func authState() async throws -> AuthState {
        try await send(try makeRequest("api/auth/state"), as: AuthState.self)
    }

    func login(name: String, password: String) async throws -> LoginResp {
        let payload: [String: String] = [
            "name": name,
            "password": password,
            "device": Host.current().localizedName ?? "Mac",
        ]
        let body = try Self.encoder.encode(payload)
        return try await send(try makeRequest("api/login", method: "POST", body: body), as: LoginResp.self)
    }

    func logout() async {
        guard let req = try? makeRequest("api/logout", method: "POST") else { return }
        _ = try? await Self.session.data(for: req)
    }

    func media(page: Int = 1, perPage: Int = 60, query: String? = nil) async throws -> MediaPage {
        var qs = "page=\(page)&per_page=\(perPage)"
        if let q = query, !q.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
           let enc = q.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) {
            qs += "&q=\(enc)"
        }
        return try await send(try makeRequest("api/media?\(qs)"), as: MediaPage.self)
    }

    func checkUploads(_ files: [CheckFileEntry]) async throws -> [Bool] {
        let body = try Self.encoder.encode(CheckRequestBody(files: files))
        let resp = try await send(try makeRequest("api/upload/check", method: "POST", body: body), as: CheckResp.self)
        return resp.exists
    }

    func fetchImageData(url: URL) async -> Data? {
        var req = URLRequest(url: url)
        AuthToken.apply(to: &req)
        guard let (data, resp) = try? await Self.session.data(for: req),
              let http = resp as? HTTPURLResponse,
              (200..<300).contains(http.statusCode)
        else { return nil }
        return data
    }

    /// Streams a file into a temporary multipart body and POSTs to /api/upload.
    func uploadFile(
        fileURL: URL,
        fileName: String,
        mime: String,
        folder: String?,
        device: String,
        onProgress: (@Sendable (_ sent: Int64, _ total: Int64) -> Void)? = nil
    ) async throws -> UploadedItemResp {
        let boundary = "----ChitraMacBoundary\(UUID().uuidString.replacingOccurrences(of: "-", with: ""))"
        let staged = FileManager.default.temporaryDirectory
            .appendingPathComponent("chitra-up-\(UUID().uuidString).multipart")
        FileManager.default.createFile(atPath: staged.path, contents: nil)
        defer { try? FileManager.default.removeItem(at: staged) }

        let safeName = fileName
            .replacingOccurrences(of: "\r", with: "")
            .replacingOccurrences(of: "\n", with: "")
            .replacingOccurrences(of: "\"", with: "_")

        let out = try FileHandle(forWritingTo: staged)
        do {
            func writeStr(_ s: String) throws { try out.write(contentsOf: Data(s.utf8)) }
            func field(_ k: String, _ v: String) throws {
                try writeStr("--\(boundary)\r\nContent-Disposition: form-data; name=\"\(k)\"\r\n\r\n\(v)\r\n")
            }
            try field("device", device)
            try field("device_make", "Apple")
            if let folder, !folder.isEmpty { try field("folder", folder) }
            try writeStr("--\(boundary)\r\nContent-Disposition: form-data; name=\"file\"; filename=\"\(safeName)\"\r\n")
            try writeStr("Content-Type: \(mime)\r\n\r\n")

            let reader = try FileHandle(forReadingFrom: fileURL)
            defer { try? reader.close() }
            var more = true
            while more {
                try Task.checkCancellation()
                // Without the pool a multi-GB video stays in memory until the end.
                more = try autoreleasepool {
                    let chunk = try reader.read(upToCount: 1 << 20) ?? Data()
                    try out.write(contentsOf: chunk)
                    return !chunk.isEmpty
                }
            }
            try writeStr("\r\n--\(boundary)--\r\n")
            try out.close()
        } catch {
            try? out.close()
            throw error
        }

        guard let url = URL(string: baseURL + "api/upload") else {
            throw ChitraAPIError.badURL(baseURL + "api/upload")
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("multipart/form-data; boundary=\(boundary)", forHTTPHeaderField: "Content-Type")
        AuthToken.apply(to: &req)

        let (data, resp) = try await Self.uploadSession.upload(
            for: req, fromFile: staged, delegate: onProgress.map(UploadProgressDelegate.init))
        guard let http = resp as? HTTPURLResponse else {
            throw ChitraAPIError.network("Invalid upload response")
        }
        guard (200..<300).contains(http.statusCode) else {
            let msg = String(data: data, encoding: .utf8)?.prefix(160) ?? ""
            throw ChitraAPIError.http(http.statusCode, String(msg))
        }
        let decoded = try Self.decoder.decode(UploadResp.self, from: data)
        guard let first = decoded.items.first else {
            throw ChitraAPIError.network("Server returned empty upload items")
        }
        return first
    }
}

/// Reports bytes sent, at most five times a second.
private final class UploadProgressDelegate: NSObject, URLSessionTaskDelegate {
    private let report: @Sendable (Int64, Int64) -> Void
    private var last = Date.distantPast // only touched on the session's serial delegate queue

    init(_ report: @escaping @Sendable (Int64, Int64) -> Void) { self.report = report }

    func urlSession(_ session: URLSession, task: URLSessionTask, didSendBodyData bytesSent: Int64,
                    totalBytesSent: Int64, totalBytesExpectedToSend: Int64) {
        let now = Date()
        guard now.timeIntervalSince(last) >= 0.2 || totalBytesSent >= totalBytesExpectedToSend else { return }
        last = now
        report(totalBytesSent, totalBytesExpectedToSend)
    }
}
