import Foundation
import Testing

@testable import SkynetCore

struct ChatGIFTests {
    // MARK: Parts of a GIF

    /// 2 by 2 pixels, with a table of 4 colors.
    private static let start = Array("GIF89a".utf8) + [2, 0, 2, 0, 0x91, 0, 0] + colors(4, 10)
    private static let end: [UInt8] = [0x3B]

    private static func colors(_ count: Int, _ first: UInt8) -> [UInt8] { (0..<count * 3).map { first + UInt8($0) } }

    private static func parts(_ data: [UInt8]) -> [UInt8] {
        stride(from: 0, to: data.count, by: 255).flatMap { start in
            let part = data[start..<min(start + 255, data.count)]
            return [UInt8(part.count)] + part
        } + [0]
    }

    /// The delay in 1/100 seconds, and the clear color 3.
    private static func control(_ delay: UInt8) -> [UInt8] { [0x21, 0xF9, 4, 0x09, delay, 0, 3, 0] }

    /// With `local`, the frame has its own table of 8 colors.
    private static func frame(local: UInt8? = nil, pixels: [UInt8] = [0x84, 0x51]) -> [UInt8] {
        [0x2C, 0, 0, 0, 0, 2, 0, 2, 0] + (local.map { [0x82] + colors(8, $0) } ?? [0]) + [2] + parts(pixels)
    }

    private static func application(_ name: String, _ parts: [UInt8]) -> [UInt8] {
        [0x21, 0xFF, 11] + Array(name.utf8) + parts
    }

    private static let loop = application("NETSCAPE2.0", [3, 1, 5, 0, 0])
    private static let comment: [UInt8] = [0x21, 0xFE] + parts(Array("Taken at home".utf8))
    private static let text: [UInt8] =
        [0x21, 0x01, 12] + [UInt8](repeating: 1, count: 12) + parts(Array("Home".utf8))

    /// XMP is no list of parts. Its last 258 bytes lead each reader of parts to the end.
    private static let xmp = application(
        "XMP DataXMP",
        Array(#"<rdf:Description exif:GPSLatitude="32,5.0N" exif:GPSLongitude="34,47.0E"/>"#.utf8)
            + [1] + (0...255).reversed().map { UInt8($0) } + [0])

    private func clean(_ bytes: [UInt8]) -> [UInt8]? {
        ChatPhotoRule.gifWithoutMetadata(Data(bytes)).map { [UInt8]($0) }
    }

    // MARK: Tests

    @Test func theFramesAndTheLoopStayAndTheMetadataGoes() throws {
        let frames = [
            Self.control(10) + Self.frame(), Self.control(20) + Self.frame(local: 40),
            Self.control(30) + Self.frame(local: 90, pixels: [UInt8](repeating: 0x21, count: 600)),
        ]
        let original =
            Self.start + Self.xmp + Self.loop + Self.comment + frames[0] + Self.xmp + frames[1] + Self.comment
            + frames[2] + Self.xmp + Self.end + Array("GPSLatitude".utf8)
        let copy = try #require(clean(original))
        #expect(copy == Self.start + Self.loop + frames.joined() + Self.end)
        #expect(Data(copy).range(of: Data("GPS".utf8)) == nil)
        #expect(Data(copy).range(of: Data("home".utf8)) == nil)
        #expect(clean(copy) == copy)
    }

    @Test func aPlainGIFStaysAsItIs() {
        let old = Array("GIF87a".utf8) + [2, 0, 2, 0, 0, 0, 0] + Self.frame(local: 40) + Self.end
        #expect(clean(old) == old)
        let other = Self.start + Self.application("ANIMEXTS1.0", [3, 1, 0, 0, 0]) + Self.frame() + Self.end
        #expect(clean(other) == other)
    }

    /// Data that a part of a larger file holds does not start at the index 0.
    @Test func aSliceIsReadFromItsStart() {
        let gif = Self.start + Self.frame() + Self.end
        #expect(ChatPhotoRule.gifWithoutMetadata(Data([1, 2, 3] + gif).dropFirst(3)) == Data(gif))
    }

    @Test func aControlBlockStaysWithItsFrame() {
        let body = Self.control(10) + Self.comment + Self.xmp + Self.frame()
        #expect(clean(Self.start + body + Self.end) == Self.start + Self.control(10) + Self.frame() + Self.end)
        // The first control block belongs to the text.
        let withText = Self.control(99) + Self.text + Self.frame()
        #expect(clean(Self.start + withText + Self.end) == Self.start + Self.frame() + Self.end)
    }

    @Test(arguments: [
        application("NETSCAPE2.0", [3, 1, 5, 0] + parts(Array("GPSLatitude".utf8))),
        application("NETSCAPE2.0", parts(Array("GPSLatitude".utf8)).dropLast() + [3, 1, 5, 0, 0]),
    ]) func aLoopBlockKeepsOnlyItsCount(_ block: [UInt8]) {
        #expect(clean(Self.start + block + Self.frame() + Self.end) == Self.start + Self.loop + Self.frame() + Self.end)
    }

    @Test(arguments: [
        application("NETSCAPE2.0", parts(Array("GPSLatitude".utf8))), application("ICCRGBG1012", parts([1, 2])),
        [0x21, 0xFF, 0], [0x21, 0x77] + parts(Array("GPSLatitude".utf8)),
    ]) func aBlockThatNoViewerNeedsGoes(_ block: [UInt8]) {
        #expect(clean(Self.start + block + Self.frame() + Self.end) == Self.start + Self.frame() + Self.end)
    }

    @Test func aFileThatIsCutAtAnyByteGivesNothing() {
        let gif =
            Self.start + Self.xmp + Self.loop + Self.comment + Self.control(10) + Self.frame() + Self.control(20)
            + Self.frame(local: 40) + Self.end
        #expect(clean(gif) != nil)
        for count in 0..<gif.count { #expect(clean(Array(gif[..<count])) == nil, "\(count)") }
    }

    /// A changed byte can give another GIF or none. It never lets the location out.
    @Test func aBrokenByteNeverCrashes() {
        let gif = Self.start + Self.loop + Self.control(10) + Self.frame(local: 40) + Self.end
        for index in gif.indices {
            for value in [0, 1, 0x21, 0x2C, 0x3B, 0x7F, 0xFF] as [UInt8] {
                var broken = gif
                broken[index] = value
                if let copy = clean(broken) { #expect(clean(copy) == copy) }
            }
        }
    }

    @Test(arguments: [
        [0xFF, 0xD8, 0xFF, 0xE1], [0x89, 0x50, 0x4E, 0x47], Array("RIFF\0\0\0\0WEBPVP8X".utf8),
        Array("\0\0\0\u{18}ftypheic".utf8), Array("\0\0\0\u{18}ftypmsf1".utf8), Array("GIF88a".utf8),
        start + end, start + loop + [0x55] + frame() + end, start + [0x21, 0xF9, 1, 0, 0] + frame() + end,
    ] as [[UInt8]]) func anyOtherFileMustBeWrittenAgain(_ bytes: [UInt8]) {
        #expect(clean(bytes) == nil)
    }
}
