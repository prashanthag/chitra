import CryptoKit
import Foundation

/// The server's quick content hash (server/app.py quick_hash), bit for bit:
/// SHA-256 of the byte size (8 bytes, big-endian), the first 256 KiB and the
/// last 64 KiB (never overlapping the head). Android and iOS compute the same
/// value. If this drifts, the server confirms nothing and no local copy can be
/// deleted.
enum ContentHash {
    static let headBytes = 256 << 10
    static let tailBytes = 64 << 10

    private static func digest(size: Int64, head: Data, tail: Data) -> String {
        var sha = SHA256()
        var be = size.bigEndian
        sha.update(data: Data(bytes: &be, count: 8))
        sha.update(data: head)
        sha.update(data: tail)
        return sha.finalize().map { String(format: "%02x", $0) }.joined()
    }

    /// Reads only the two windows the hash covers.
    static func ofFile(at url: URL) throws -> (hash: String, size: Int64) {
        let handle = try FileHandle(forReadingFrom: url)
        defer { try? handle.close() }
        let size = Int64(try handle.seekToEnd())
        try handle.seek(toOffset: 0)
        let head = try handle.read(upToCount: headBytes) ?? Data()
        var tail = Data()
        if size > Int64(headBytes) {
            try handle.seek(toOffset: UInt64(max(Int64(headBytes), size - Int64(tailBytes))))
            tail = try handle.read(upToCount: tailBytes) ?? Data()
        }
        return (digest(size: size, head: head, tail: tail), size)
    }

    /// For Apple Photos items, whose bytes arrive front to back in chunks.
    struct Streaming {
        private var head = Data()
        private var tail = Data()
        private(set) var size: Int64 = 0

        mutating func append(_ chunk: Data) {
            size += Int64(chunk.count)
            let toHead = min(chunk.count, ContentHash.headBytes - head.count)
            head.append(chunk.prefix(toHead))
            // Only bytes past the head can belong to the tail window.
            tail.append(chunk.dropFirst(toHead))
            if tail.count > ContentHash.tailBytes {
                tail = Data(tail.suffix(ContentHash.tailBytes))
            }
        }

        func finalize() -> (hash: String, size: Int64) {
            (ContentHash.digest(size: size, head: head, tail: tail), size)
        }
    }
}
