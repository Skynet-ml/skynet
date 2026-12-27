import Foundation

/// The answer of `GET /billing/byok/models`.
public struct ProviderKeyCatalog: Decodable, Sendable {
    let models: [ProviderKeyModel]
}

/// A model that a saved key pays for.
public struct ProviderKeyModel: Decodable, Equatable, Identifiable, Sendable {
    /// The model id for the chat request.
    public let id: String
    public let label: String
    /// `byok_provider` of the chat request. Its `token_source` is then `byok`.
    public let provider: String?

    private enum CodingKeys: String, CodingKey {
        case label
        case id = "value"
        case provider = "byok_provider"
    }
}

/// One key of the group "Your keys" in the model picker, with the models that it pays for.
public struct ProviderKeyGroup: Equatable, Identifiable, Sendable {
    public let key: ProviderKey
    /// Empty for a key that did not pass its test. The picker then shows the name and "Test key".
    public let models: [ProviderKeyModel]

    public var id: String { key.id }

    /// Returns the groups for the picker.
    ///
    /// The server uses only the first key of a provider that is on. A later key of the same provider would name
    /// the wrong payer, so it is left out.
    public static func groups(keys: [ProviderKey], catalog: ProviderKeyCatalog) -> [ProviderKeyGroup] {
        var seen: Set<String> = []
        return keys.compactMap { key in
            guard key.state != .off, seen.insert(key.provider).inserted else { return nil }
            let models = key.state == .works ? catalog.models.filter { $0.provider == key.provider } : []
            // A working key without a model has nothing to pick and nothing to test.
            return key.state == .works && models.isEmpty ? nil : ProviderKeyGroup(key: key, models: models)
        }
    }
}
