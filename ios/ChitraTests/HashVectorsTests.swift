import XCTest
@testable import Chitra

final class HashVectorsTests: XCTestCase {
    private func vectors() throws -> [(Int, String)] {
        let doc = try JSONSerialization.jsonObject(with: try ContractTests.fixture("hash_vectors")) as! [String: Any]
        return (doc["vectors"] as! [[String: Any]]).map { ($0["size"] as! Int, $0["hash"] as! String) }
    }

    private func bytes(_ n: Int) -> Data {
        Data((0..<n).map { UInt8(truncatingIfNeeded: $0 &* 31 &+ ($0 >> 8) &* 7) })
    }

    // REQ-HASH-001 REQ-IOS-011: the phone's hash equals the server's at every
    // boundary of the head/tail windows, whole-buffer and streamed.
    func testMatchesTheServerAtEveryBoundary() throws {
        let vs = try vectors()
        XCTAssertEqual(15, vs.count)
        for (size, hash) in vs {
            let data = bytes(size)
            XCTAssertEqual(hash, ContentHash.of(data), "whole, size \(size)")
            var s = ContentHash.Streaming()
            var i = 0
            while i < size {                                  // odd chunk sizes cross every boundary
                let n = min(size - i, 70_001)
                s.append(data.subdata(in: i..<(i + n)))
                i += n
            }
            XCTAssertEqual(hash, s.finalize(), "streamed, size \(size)")
        }
    }

    // REQ-HASH-001: a Data slice (non-zero startIndex) hashes like a copy.
    func testSlicesHashLikeCopies() throws {
        let big = bytes(400_000)
        let slice = big[10_000..<big.count]
        XCTAssertEqual(ContentHash.of(Data(slice)), ContentHash.of(slice))
    }
}
