import Foundation

/// A lenient view of one JSON value. Every read is optional, so an unknown field, a missing field
/// or a changed type gives `nil` and never fails the answer around it.
struct SetupJSON {
    let value: Any?

    init(_ value: Any?) {
        self.value = value is NSNull ? nil : value
    }

    init(data: Data) throws(RunSetupFailure) {
        guard let value = try? JSONSerialization.jsonObject(with: data, options: [.fragmentsAllowed]) else {
            throw .unreadable
        }
        self.init(value)
    }

    subscript(key: String) -> SetupJSON { SetupJSON((value as? [String: Any])?[key]) }

    var object: [String: Any]? { value as? [String: Any] }
    var array: [SetupJSON]? { (value as? [Any])?.map { SetupJSON($0) } }
    var string: String? { value as? String }
    /// Text with more than white space.
    var text: String? {
        string.flatMap { $0.contains { !$0.isWhitespace } ? $0 : nil }
    }
    var bool: Bool? { value as? Bool }
    var int: Int? { value as? Int }
    var strings: [String] { array?.compactMap(\.string) ?? [] }
}
