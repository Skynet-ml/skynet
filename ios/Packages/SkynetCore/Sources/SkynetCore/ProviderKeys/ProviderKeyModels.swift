/// One key of the group "Your keys" in the model picker, with the models that it pays for.
public struct ProviderKeyGroup: Equatable, Identifiable, Sendable {
    public let key: ProviderKey
    /// Empty for a key that did not pass its test, and for one that has no model for a chat.
    public let models: [ChatModelChoice]

    public var id: String { key.id }

    /// Returns the groups for the picker. Without a key that is on, there are none.
    public static func groups(keys: [ProviderKey], models: [ChatModelChoice]) -> [ProviderKeyGroup] {
        var seen: Set<String> = []
        return keys.compactMap { key in
            guard key.state != .off, seen.insert(key.provider).inserted else { return nil }
            return ProviderKeyGroup(
                key: key, models: key.state == .works ? models.filter { $0.keyProvider == key.provider } : [])
        }
    }
}

extension [ProviderKey] {
    /// The server uses only the first key of a provider that is on.
    func used(for provider: String) -> ProviderKey? { first { $0.provider == provider && $0.state != .off } }
}
