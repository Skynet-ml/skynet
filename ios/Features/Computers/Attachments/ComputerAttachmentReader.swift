import Foundation
import ImageIO
import SkynetCore
import UniformTypeIdentifiers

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

    /// Decides from the content, because the name can have no extension or a wrong one. The first bytes are the
    /// ones that the computer looks at, so a broken image that ImageIO refuses is an image too.
    func isImage() async throws -> Bool {
        let handle = try FileHandle(forReadingFrom: url)
        defer { try? handle.close() }
        let head = try handle.read(upToCount: 12) ?? Data()
        let starts = [Data([0x89]) + Data("PNG\r\n".utf8), Data([0xFF, 0xD8, 0xFF]), Data("GIF8".utf8)]
        if starts.contains(where: { head.starts(with: $0) }) { return true }
        let end = String(decoding: head.dropFirst(8), as: UTF8.self)
        if head.starts(with: Data("RIFF".utf8)), end == "WEBP" { return true }
        if head.dropFirst(4).starts(with: Data("ftyp".utf8)), Self.imageBrands.contains(end) { return true }
        // ImageIO also knows TIFF and the raw formats of cameras. A Targa file has no mark of its own, so other
        // files look like one, and it has no location.
        guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
            let type = CGImageSourceGetType(source).flatMap({ UTType($0 as String) })
        else { return false }
        return type.conforms(to: .image) && type != .svg && type.identifier != "com.truevision.tga-image"
    }

    /// The marks of HEIC and AVIF.
    private static let imageBrands: Set = [
        "heic", "heix", "hevc", "hevx", "heim", "heis", "hevm", "hevs", "mif1", "msf1", "avif", "avis",
    ]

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
