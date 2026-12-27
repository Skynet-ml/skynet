import Foundation

/// Any JSON value: the arguments and the result of a tool have no fixed shape.
public enum ChatJSON: Sendable, Equatable {
    case null
    case bool(Bool)
    case integer(Int64)
    case number(Double)
    case string(String)
    case array([ChatJSON])
    case object([String: ChatJSON])

    /// JSON has one number type, so `12` and `12.0` are the same value.
    public static func == (left: ChatJSON, right: ChatJSON) -> Bool {
        switch (left, right) {
        case (.null, .null): true
        case let (.bool(a), .bool(b)): a == b
        case let (.integer(a), .integer(b)): a == b
        case let (.integer(a), .number(b)), let (.number(b), .integer(a)): Double(a) == b
        case let (.number(a), .number(b)): a == b
        case let (.string(a), .string(b)): a == b
        case let (.array(a), .array(b)): a == b
        case let (.object(a), .object(b)): a == b
        default: false
        }
    }

    public var string: String? {
        if case let .string(value) = self { value } else { nil }
    }

    public var bool: Bool? {
        if case let .bool(value) = self { value } else { nil }
    }

    public var int: Int? {
        switch self {
        case let .integer(value): Int(exactly: value)
        case let .number(value): Int(exactly: value)
        default: nil
        }
    }

    public var double: Double? {
        switch self {
        case let .integer(value): Double(value)
        case let .number(value): value
        default: nil
        }
    }

    public var array: [ChatJSON]? {
        if case let .array(value) = self { value } else { nil }
    }

    public var object: [String: ChatJSON]? {
        if case let .object(value) = self { value } else { nil }
    }
}

extension ChatJSON: Codable {
    public init(from decoder: any Decoder) throws {
        let box = try decoder.singleValueContainer()
        if box.decodeNil() {
            self = .null
        } else if let value = try? box.decode(Bool.self) {
            self = .bool(value)
        } else if let value = try? box.decode(Int64.self) {
            self = .integer(value)
        } else if let value = try? box.decode(Double.self) {
            self = .number(value)
        } else if let value = try? box.decode(String.self) {
            self = .string(value)
        } else if let value = try? box.decode([ChatJSON].self) {
            self = .array(value)
        } else {
            self = .object(try box.decode([String: ChatJSON].self))
        }
    }

    public func encode(to encoder: any Encoder) throws {
        var box = encoder.singleValueContainer()
        switch self {
        case .null: try box.encodeNil()
        case let .bool(value): try box.encode(value)
        case let .integer(value): try box.encode(value)
        case let .number(value): try box.encode(value)
        case let .string(value): try box.encode(value)
        case let .array(value): try box.encode(value)
        case let .object(value): try box.encode(value)
        }
    }
}

/// Takes the known fields out of an object, so the fields that stay are the unknown ones.
struct ChatFields {
    private(set) var rest: [String: ChatJSON]

    init(_ object: [String: ChatJSON]) {
        rest = object
    }

    mutating func json(_ name: String) -> ChatJSON? {
        rest.removeValue(forKey: name)
    }

    /// Null reads as a missing field.
    mutating func string(_ name: String) -> String? { json(name)?.string }
    mutating func int(_ name: String) -> Int? { json(name)?.int }
    mutating func double(_ name: String) -> Double? { json(name)?.double }
    mutating func bool(_ name: String) -> Bool? { json(name)?.bool }
    mutating func flag(_ name: String) -> Bool { bool(name) ?? false }
    mutating func strings(_ name: String) -> [String]? { json(name)?.array?.compactMap(\.string) }

    /// A non-empty string: the server writes "" for "none" in some fields.
    mutating func text(_ name: String) -> String? {
        guard let value = string(name), !value.isEmpty else { return nil }
        return value
    }

    /// The entries of a list. An entry that this version cannot read drops out.
    mutating func list<Item>(_ name: String, _ read: (inout ChatFields) -> Item?) -> [Item]? {
        json(name)?.array?.compactMap { entry in
            guard let object = entry.object else { return nil }
            var fields = ChatFields(object)
            return read(&fields)
        }
    }
}
