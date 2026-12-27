import Foundation

/// The only byte form that is signed, MACed, hashed or authenticated:
/// a purpose label, then each field with a 4-byte big-endian length.
struct CanonicalBytes {
    private(set) var data: Data

    init(_ label: StaticString) {
        data = Data(label.description.utf8)
    }

    mutating func add(_ field: Data) {
        addCount(field.count)
        data.append(field)
    }

    mutating func add(_ field: String) {
        add(Data(field.utf8))
    }

    mutating func add(_ field: Int) {
        add(withUnsafeBytes(of: UInt64(field).bigEndian) { Data($0) })
    }

    /// Adds a 4-byte count and then each number as a field.
    mutating func add(_ list: [Int]) {
        addCount(list.count)
        for item in list { add(item) }
    }

    mutating func add(_ role: RemoteRole) {
        add(role.rawValue)
    }

    private mutating func addCount(_ count: Int) {
        withUnsafeBytes(of: UInt32(count).bigEndian) { data.append(contentsOf: $0) }
    }
}

enum RemoteRole: String, Sendable {
    case computer
    case phone

    var other: RemoteRole { self == .computer ? .phone : .computer }
}
