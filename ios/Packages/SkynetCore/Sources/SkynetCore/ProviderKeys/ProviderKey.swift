import Foundation

/// A saved key as the server shows it. The server never sends the full key.
public struct ProviderKey: Decodable, Equatable, Identifiable, Sendable {
    public enum State: Equatable, Sendable {
        case works
        case notChecked
        /// The provider refused it.
        case failed
        /// Another client turned it off.
        case off
    }

    public let id: String
    let provider: String
    public let label: String?
    /// Empty for a server that needs no key.
    public let last4: String
    let isDisabled: Bool
    var status: String

    static let failedStatus = "invalid"

    /// A custom endpoint from another client has a provider that the list does not know.
    public var name: String { KeyProvider.all.first { $0.id == provider }?.name ?? provider }

    public var state: State {
        if isDisabled { return .off }
        return switch status {
        case "verified": .works
        case Self.failedStatus: .failed
        default: .notChecked
        }
    }

    private enum CodingKeys: String, CodingKey {
        case id, provider, label, last4, status
        case isDisabled = "disabled"
    }
}

struct ProviderKeyList: Decodable {
    let keys: [ProviderKey]
}

extension SessionRequest {
    private static let providerKeysPath = "/billing/byok/keys"

    static let providerKeys = Self(method: "GET", path: providerKeysPath)
    /// Its answer decodes as `ProviderKeyCatalog`. The server asks each provider, so it can take some seconds.
    public static let providerKeyModels = Self(method: "GET", path: "/billing/byok/models", timeout: 60)

    /// Holds only the fields that a phone may send. The server refuses each other field, also an empty one.
    static func addProviderKey(_ form: ProviderKeyForm) -> Self {
        var body = ["provider": form.provider?.id ?? "", "secret": form.secret.trimmed]
        let label = form.label.trimmingCharacters(in: .whitespacesAndNewlines)
        if !label.isEmpty { body["label"] = label }
        // A dictionary of strings always encodes.
        return Self(method: "POST", path: providerKeysPath, body: try? JSONEncoder().encode(body))
    }

    static func testProviderKey(_ id: String) -> Self {
        Self(method: "POST", path: "\(providerKeysPath)/\(escaped(id))/verify")
    }

    static func deleteProviderKey(_ id: String) -> Self {
        Self(method: "DELETE", path: "\(providerKeysPath)/\(escaped(id))")
    }

    private static func escaped(_ id: String) -> String {
        id.addingPercentEncoding(withAllowedCharacters: .alphanumerics) ?? ""
    }
}
