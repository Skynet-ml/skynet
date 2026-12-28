import Foundation
import SkynetCore

#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

/// Reads a file in parts, so that a large file is never in memory as a whole.
struct ComputerAttachmentReader: Sendable {
    let url: URL

    func size() throws -> Int {
        let handle = try FileHandle(forReadingFrom: url)
        defer { try? handle.close() }
        return Int(try handle.seekToEnd())
    }

    func part(_ index: Int) async throws -> Data {
        let handle = try FileHandle(forReadingFrom: url)
        defer { try? handle.close() }
        try handle.seek(toOffset: UInt64(index * ComputerAttachmentLimits.partBytes))
        return try handle.read(upToCount: ComputerAttachmentLimits.partBytes) ?? Data()
    }

    func sha256() async throws -> String {
        let handle = try FileHandle(forReadingFrom: url)
        defer { try? handle.close() }
        var hash = SHA256()
        while let data = try handle.read(upToCount: ComputerAttachmentLimits.partBytes), !data.isEmpty {
            hash.update(data: data)
        }
        return Data(hash.finalize()).base64URL
    }
}
