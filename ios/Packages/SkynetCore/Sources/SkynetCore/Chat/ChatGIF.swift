import Foundation

extension ChatPhotoRule {
    /// A copy of a GIF with only what a viewer needs to play it: the frames, their delays and clear parts, and the
    /// loop. A comment, an application's block (XMP holds a location in one), a block of an unknown kind and the
    /// bytes after the end stay out.
    ///
    /// Nil when the data is no GIF, or when it is cut or broken. Never send the bytes then: write the photo again.
    public static func gifWithoutMetadata(_ data: Data) -> Data? {
        var reader = GIFReader(bytes: [UInt8](data))
        return reader.copy().map { Data($0) }
    }
}

/// Walks the blocks of a GIF (the GIF89a specification). Each read is nil after the end of the bytes.
private struct GIFReader {
    /// The applications whose block tells how often the frames play.
    private static let loops = ["NETSCAPE2.0", "ANIMEXTS1.0"].map { Array($0.utf8) }

    let bytes: [UInt8]
    private var place = 0

    init(bytes: [UInt8]) {
        self.bytes = bytes
    }

    mutating func copy() -> [UInt8]? {
        guard let header = take(6), ["GIF87a", "GIF89a"].contains(where: { Array($0.utf8) == Array(header) }),
            let screen = take(7), let colors = takeColors(screen[screen.startIndex + 4])
        else { return nil }
        var result = header + screen + colors
        /// The delay and the clear color of the next picture. They belong to that picture only.
        var control: [UInt8] = []
        var hasFrame = false
        while let kind = take(1)?.first {
            switch kind {
            case 0x2C:
                guard let frame = take(9), let colors = takeColors(frame.last!), let codeSize = take(1),
                    let pixels = takeParts()
                else { return nil }
                result += control + [kind] + frame + colors + codeSize + pixels.joined() + [0]
                (control, hasFrame) = ([], true)
            case 0x21:
                guard let label = take(1)?.first, let parts = takeParts() else { return nil }
                switch label {
                case 0xF9:
                    guard parts.count == 1, parts[0].count == 5 else { return nil }
                    control = [kind, label] + parts[0] + [0]
                case 0xFF:
                    result += Self.loop(parts)
                case 0x01:
                    // A text takes the control block before it. No viewer shows it, and it can say anything.
                    control = []
                default:
                    break
                }
            case 0x3B:
                return hasFrame ? result + [kind] : nil
            default:
                return nil
            }
        }
        return nil
    }

    /// The block again with only the count. Another part of it could hold any data.
    private static func loop(_ parts: [ArraySlice<UInt8>]) -> [UInt8] {
        guard let name = parts.first, name.first == 11, loops.contains(Array(name.dropFirst())),
            let count = parts.dropFirst().first(where: { $0.starts(with: [3, 1]) })
        else { return [] }
        return [0x21, 0xFF] + name + count + [0]
    }

    /// The color table that the flags of a screen or a frame announce.
    private mutating func takeColors(_ flags: UInt8) -> ArraySlice<UInt8>? {
        take(flags & 0x80 == 0 ? 0 : 3 << (Int(flags & 7) + 1))
    }

    /// The parts of a block, each with its length before it, without the zero at their end.
    private mutating func takeParts() -> [ArraySlice<UInt8>]? {
        var parts: [ArraySlice<UInt8>] = []
        while place < bytes.count {
            let length = Int(bytes[place])
            guard let part = take(length + 1) else { return nil }
            if length == 0 { return parts }
            parts.append(part)
        }
        return nil
    }

    private mutating func take(_ count: Int) -> ArraySlice<UInt8>? {
        guard count <= bytes.count - place else { return nil }
        defer { place += count }
        return bytes[place..<place + count]
    }
}
