import Foundation

/// The JSON values that a remote control message can hold.
///
/// Foundation decoders accept a key that appears twice, `1.0` as a number and
/// texts that Python refuses. Both sides must read each text in the same way,
/// so this small decoder refuses all of that.
enum WireValue {
    case object([String: WireValue])
    case array([WireValue])
    case string(String)
    case integer(Int)
}

/// A JSON number above this loses digits in decoders that use a double.
let maxJSONInteger = (1 << 53) - 1
let maxHandshakeWireBytes = 8 * 1024

/// The fields of one decoded object. Each field is read once, and `end` refuses the rest.
struct WireFields {
    private var values: [String: WireValue]

    init(_ value: WireValue) throws {
        guard case .object(let values) = value else { throw RemoteControlError.malformed }
        self.values = values
    }

    init(_ text: String, kind: String, limit: Int = maxHandshakeWireBytes) throws {
        guard text.utf8.count <= limit else { throw RemoteControlError.tooLarge }
        var parser = WireParser(bytes: Array(text.utf8))
        try self.init(parser.parse())
        guard try sameBytes(string("kind"), kind) else { throw RemoteControlError.malformed }
    }

    mutating func value(_ name: String) throws -> WireValue {
        guard let value = values.removeValue(forKey: name) else { throw RemoteControlError.malformed }
        return value
    }

    mutating func string(_ name: String) throws -> String {
        guard case .string(let text) = try value(name) else { throw RemoteControlError.malformed }
        return text
    }

    mutating func integer(_ name: String) throws -> Int {
        guard case .integer(let number) = try value(name) else { throw RemoteControlError.malformed }
        return number
    }

    mutating func bytes(_ name: String, count: Int? = nil) throws -> Data {
        let data = try Data(strictBase64URL: string(name))
        guard count == nil || data.count == count else { throw RemoteControlError.malformed }
        return data
    }

    mutating func publicKey(_ name: String) throws -> Data {
        let key = try bytes(name, count: publicKeyByteCount)
        try checkPublicKey(key)
        return key
    }

    mutating func deviceID(_ name: String) throws -> String {
        let id = try string(name)
        guard isDeviceID(id) else { throw RemoteControlError.malformed }
        return id
    }

    /// Reads 1 to 16 numbers that only go up.
    mutating func versions() throws -> [Int] {
        guard case .array(let items) = try value("versions"), (1...16).contains(items.count) else {
            throw RemoteControlError.malformed
        }
        var versions: [Int] = []
        for item in items {
            guard case .integer(let number) = item, number > versions.last ?? 0, number <= 65535 else {
                throw RemoteControlError.malformed
            }
            versions.append(number)
        }
        return versions
    }

    func end() throws {
        guard values.isEmpty else { throw RemoteControlError.malformed }
    }
}

/// Swift compares strings by Unicode equivalence. Python and every MAC here compare bytes.
func sameBytes(_ first: String, _ second: String) -> Bool {
    first.utf8.elementsEqual(second.utf8)
}

func isDeviceID(_ text: String) -> Bool {
    text.utf8.count == 32
        && text.utf8.allSatisfy { (UInt8(ascii: "a")...UInt8(ascii: "z")).contains($0) || (UInt8(ascii: "2")...UInt8(ascii: "7")).contains($0) }
}

func encodeWire(_ kind: String, _ fields: [(String, WireValue)]) -> String {
    encodeObject([("kind", .string(kind))] + fields)
}

func encodeObject(_ fields: [(String, WireValue)]) -> String {
    "{" + fields.map { "\(encodeString($0.0)):\(encodeValue($0.1))" }.joined(separator: ",") + "}"
}

private func encodeValue(_ value: WireValue) -> String {
    switch value {
    case .object(let fields): encodeObject(fields.sorted { $0.key < $1.key }.map { ($0.key, $0.value) })
    case .array(let items): "[" + items.map(encodeValue).joined(separator: ",") + "]"
    case .string(let text): encodeString(text)
    case .integer(let number): String(number)
    }
}

private func encodeString(_ text: String) -> String {
    var out: [UInt8] = [UInt8(ascii: "\"")]
    for byte in text.utf8 {
        switch byte {
        case UInt8(ascii: "\""), UInt8(ascii: "\\"):
            out += [UInt8(ascii: "\\"), byte]
        case 0..<0x20:
            out += Array("\\u00".utf8) + hexDigits(byte)
        default:
            out.append(byte)
        }
    }
    out.append(UInt8(ascii: "\""))
    return String(decoding: out, as: UTF8.self)
}

private func hexDigits(_ byte: UInt8) -> [UInt8] {
    let digits = Array("0123456789abcdef".utf8)
    return [digits[Int(byte >> 4)], digits[Int(byte & 15)]]
}

extension Data {
    /// Base64url with no padding, as the protocol has it.
    public var base64URL: String {
        base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }

    /// Reads base64url and refuses padding and unused bits that are not zero.
    init(strictBase64URL text: String) throws {
        var standard: [UInt8] = []
        standard.reserveCapacity(text.utf8.count + 3)
        for byte in text.utf8 {
            switch byte {
            case UInt8(ascii: "A")...UInt8(ascii: "Z"), UInt8(ascii: "a")...UInt8(ascii: "z"),
                UInt8(ascii: "0")...UInt8(ascii: "9"):
                standard.append(byte)
            case UInt8(ascii: "-"): standard.append(UInt8(ascii: "+"))
            case UInt8(ascii: "_"): standard.append(UInt8(ascii: "/"))
            default: throw RemoteControlError.malformed
            }
        }
        while standard.count % 4 != 0 { standard.append(UInt8(ascii: "=")) }
        guard let data = Data(base64Encoded: Data(standard)), sameBytes(data.base64URL, text) else {
            throw RemoteControlError.malformed
        }
        self = data
    }
}

/// Reads JSON with objects, arrays, strings and numbers from 0 to 2^53 - 1. Refuses all else.
private struct WireParser {
    let bytes: [UInt8]
    var position = 0

    // The deepest valid value is a number in the versions in the header in the message.
    private static let maxDepth = 4

    init(bytes: [UInt8]) {
        self.bytes = bytes
    }

    mutating func parse() throws -> WireValue {
        let value = try readValue(depth: 1)
        skipSpace()
        guard position == bytes.count else { throw RemoteControlError.malformed }
        return value
    }

    private mutating func readValue(depth: Int) throws -> WireValue {
        skipSpace()
        guard depth <= Self.maxDepth else { throw RemoteControlError.malformed }
        switch try peek() {
        case UInt8(ascii: "{"): return try readObject(depth: depth)
        case UInt8(ascii: "["): return try readArray(depth: depth)
        case UInt8(ascii: "\""): return .string(try readString())
        case UInt8(ascii: "0")...UInt8(ascii: "9"): return .integer(try readInteger())
        default: throw RemoteControlError.malformed
        }
    }

    private mutating func readObject(depth: Int) throws -> WireValue {
        position += 1
        var fields: [String: WireValue] = [:]
        skipSpace()
        if try take(UInt8(ascii: "}")) { return .object(fields) }
        while true {
            skipSpace()
            let name = try readString()
            // Every known name is ASCII. Two other names can be equal in Swift with different bytes.
            guard name.utf8.allSatisfy({ $0 < 0x80 }), fields[name] == nil else { throw RemoteControlError.malformed }
            skipSpace()
            guard try take(UInt8(ascii: ":")) else { throw RemoteControlError.malformed }
            fields[name] = try readValue(depth: depth + 1)
            skipSpace()
            if try take(UInt8(ascii: "}")) { return .object(fields) }
            guard try take(UInt8(ascii: ",")) else { throw RemoteControlError.malformed }
        }
    }

    private mutating func readArray(depth: Int) throws -> WireValue {
        position += 1
        var items: [WireValue] = []
        skipSpace()
        if try take(UInt8(ascii: "]")) { return .array(items) }
        while true {
            items.append(try readValue(depth: depth + 1))
            skipSpace()
            if try take(UInt8(ascii: "]")) { return .array(items) }
            guard try take(UInt8(ascii: ",")) else { throw RemoteControlError.malformed }
        }
    }

    private mutating func readInteger() throws -> Int {
        let start = position
        while position < bytes.count, (UInt8(ascii: "0")...UInt8(ascii: "9")).contains(bytes[position]) {
            position += 1
        }
        let digits = bytes[start..<position]
        guard digits.count == 1 || digits.first != UInt8(ascii: "0"), digits.count <= 16,
            let number = Int(String(decoding: digits, as: UTF8.self)), number <= maxJSONInteger
        else { throw RemoteControlError.malformed }
        return number
    }

    private mutating func readString() throws -> String {
        guard try take(UInt8(ascii: "\"")) else { throw RemoteControlError.malformed }
        var out: [UInt8] = []
        while true {
            let byte = try peek()
            position += 1
            switch byte {
            case UInt8(ascii: "\""): return String(decoding: out, as: UTF8.self)
            case UInt8(ascii: "\\"): out += String(try readEscape()).utf8
            case 0..<0x20: throw RemoteControlError.malformed
            default: out.append(byte)
            }
        }
    }

    private mutating func readEscape() throws -> Unicode.Scalar {
        let byte = try peek()
        position += 1
        switch byte {
        case UInt8(ascii: "\""), UInt8(ascii: "\\"), UInt8(ascii: "/"): return Unicode.Scalar(byte)
        case UInt8(ascii: "b"): return "\u{8}"
        case UInt8(ascii: "f"): return "\u{c}"
        case UInt8(ascii: "n"): return "\n"
        case UInt8(ascii: "r"): return "\r"
        case UInt8(ascii: "t"): return "\t"
        case UInt8(ascii: "u"): return try readUnicodeEscape()
        default: throw RemoteControlError.malformed
        }
    }

    private mutating func readUnicodeEscape() throws -> Unicode.Scalar {
        let first = try readHex()
        var value = first
        if (0xD800..<0xDC00).contains(first) {
            guard try take(UInt8(ascii: "\\")), try take(UInt8(ascii: "u")) else { throw RemoteControlError.malformed }
            let second = try readHex()
            guard (0xDC00..<0xE000).contains(second) else { throw RemoteControlError.malformed }
            value = 0x10000 + (first - 0xD800) << 10 + (second - 0xDC00)
        }
        // This is nil for a lone second half.
        guard let scalar = Unicode.Scalar(value) else { throw RemoteControlError.malformed }
        return scalar
    }

    private mutating func readHex() throws -> UInt32 {
        guard position + 4 <= bytes.count else { throw RemoteControlError.malformed }
        let digits = bytes[position..<position + 4]
        // `UInt32(_:radix:)` alone also accepts a plus sign.
        guard digits.allSatisfy({ Character(Unicode.Scalar($0)).isHexDigit }),
            let value = UInt32(String(decoding: digits, as: UTF8.self), radix: 16)
        else { throw RemoteControlError.malformed }
        position += 4
        return value
    }

    private func peek() throws -> UInt8 {
        guard position < bytes.count else { throw RemoteControlError.malformed }
        return bytes[position]
    }

    private mutating func take(_ byte: UInt8) throws -> Bool {
        guard try peek() == byte else { return false }
        position += 1
        return true
    }

    private mutating func skipSpace() {
        while position < bytes.count, [0x20, 0x09, 0x0A, 0x0D].contains(bytes[position]) { position += 1 }
    }
}
