import Foundation

/// The one-time secret from the screen of the computer.
public struct PairingCode: Sendable {
    let secret: Data
    /// Only a QR code names the computer.
    let computerID: String?

    /// Reads the text of the QR code.
    public init(scanned text: String) throws {
        let parts = text.utf8.split(separator: UInt8(ascii: ":"), omittingEmptySubsequences: false).map { String(decoding: $0, as: UTF8.self) }
        guard parts.count >= 2, sameBytes(parts[0], "skynet-pair"),
            (1...5).contains(parts[1].utf8.count), parts[1].utf8.first != UInt8(ascii: "0"),
            parts[1].utf8.allSatisfy({ (UInt8(ascii: "0")...UInt8(ascii: "9")).contains($0) }),
            let version = Int(parts[1])
        else { throw RemoteControlError.badCode }
        // Another version can have other fields, so the version comes first.
        guard remoteControlVersions.contains(version) else {
            throw version > remoteControlVersions.max() ?? 0 ? RemoteControlError.updatePhone : .updateComputer
        }
        guard parts.count == 4, isDeviceID(parts[2]) else { throw RemoteControlError.badCode }
        computerID = parts[2]
        secret = try Self.decode(Array(parts[3].utf8))
    }

    /// Reads the code that a person typed. Case, spaces and dashes do not count.
    public init(typed text: String) throws {
        computerID = nil
        secret = try Self.decode(text.utf8.filter { $0 != UInt8(ascii: " ") && $0 != UInt8(ascii: "-") })
    }

    /// Reads 26 Crockford base32 characters. They hold 130 bits, so the last 2 must be zero.
    private static func decode(_ characters: [UInt8]) throws -> Data {
        let alphabet = Array("0123456789ABCDEFGHJKMNPQRSTVWXYZ".utf8)
        guard characters.count == 26 else { throw RemoteControlError.badCode }
        var out = Data()
        var buffer = 0
        var bits = 0
        for character in characters {
            let isSmall = (UInt8(ascii: "a")...UInt8(ascii: "z")).contains(character)
            var letter = isSmall ? character - 32 : character
            if letter == UInt8(ascii: "O") { letter = UInt8(ascii: "0") }
            if letter == UInt8(ascii: "I") || letter == UInt8(ascii: "L") { letter = UInt8(ascii: "1") }
            guard let value = alphabet.firstIndex(of: letter) else { throw RemoteControlError.badCode }
            buffer = (buffer << 5 | value) & 0xFFF
            bits += 5
            if bits >= 8 {
                bits -= 8
                out.append(UInt8(buffer >> bits & 0xFF))
            }
        }
        guard buffer & 3 == 0 else { throw RemoteControlError.badCode }
        return out
    }
}

/// Makes the name that the computer shows: NFC, at most 64 characters, one kind
/// of space, and no control, direction or blank characters. The computer refuses others.
/// A name of only spaces and marks becomes empty.
func cleanPhoneName(_ name: String) -> String {
    var kept = String.UnicodeScalarView()
    for scalar in name.unicodeScalars where !isBlankInName(scalar) {
        switch scalar.properties.generalCategory {
        case .spaceSeparator: kept.append(" ")
        case .control, .format, .surrogate, .privateUse, .lineSeparator, .paragraphSeparator: break
        default: kept.append(scalar)
        }
    }
    let normal = trimSpaces(String(kept).precomposedStringWithCanonicalMapping)
    let short = trimSpaces(String(String.UnicodeScalarView(normal.unicodeScalars.prefix(64))))
    return short.unicodeScalars.allSatisfy(isSpaceOrMark) ? "" : short
}

/// All that Unicode shows as nothing, and the empty Braille cell. `pairing.py` has a copy.
private func isBlankInName(_ scalar: Unicode.Scalar) -> Bool {
    switch scalar.value {
    case 0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x180B...0x180F, 0x2065, 0x2800, 0x3164, 0xFE00...0xFE0F, 0xFFA0,
        0xFFF0...0xFFF8, 0xE0000...0xE0FFF:
        true
    default: false
    }
}

private func isSpaceOrMark(_ scalar: Unicode.Scalar) -> Bool {
    switch scalar.properties.generalCategory {
    case .spaceSeparator, .nonspacingMark, .spacingMark, .enclosingMark: true
    default: false
    }
}

private func trimSpaces(_ text: String) -> String {
    text.trimmingCharacters(in: CharacterSet(charactersIn: " "))
}
