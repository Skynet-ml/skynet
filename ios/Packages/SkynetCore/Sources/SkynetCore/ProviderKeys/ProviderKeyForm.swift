import Foundation

/// A key that the person types. It never prints itself, so a log or an error text cannot hold it.
public struct ProviderKeySecret: Sendable, CustomStringConvertible, CustomDebugStringConvertible, CustomReflectable {
    /// Only the text field and the request read it.
    public var text = ""

    public init() {}

    public var description: String { "(hidden key)" }
    public var debugDescription: String { description }
    public var customMirror: Mirror { Mirror(self, children: []) }

    /// The server also removes the spaces around a pasted key.
    var trimmed: String { text.trimmingCharacters(in: .whitespacesAndNewlines) }

    /// What the server keeps to name the key.
    var last4: String { trimmed.count < 4 ? "····" : String(trimmed.suffix(4)) }
}

/// The fields of a new key. The page owns it, so the key goes away with the page, also on a sign-out.
public struct ProviderKeyForm: Sendable {
    /// The server refuses a longer label.
    static let labelLimit = 120

    /// Nil until the person picks one: a key must not go to a provider that nobody chose.
    public var provider: KeyProvider?
    public var label = "" {
        didSet {
            guard label.unicodeScalars.count > Self.labelLimit else { return }
            label = String(String.UnicodeScalarView(label.unicodeScalars.prefix(Self.labelLimit)))
        }
    }
    public var secret = ProviderKeySecret()

    public init() {}

    public var isComplete: Bool { provider != nil && !secret.trimmed.isEmpty }

    /// Call it when the app goes to the background and when the page closes.
    public mutating func clearSecret() { secret = ProviderKeySecret() }

    /// Returns the filled form for one send and empties the key field at once.
    public mutating func take() -> ProviderKeyForm? {
        guard isComplete else { return nil }
        defer { clearSecret() }
        return self
    }
}
