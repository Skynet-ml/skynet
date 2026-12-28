/// A provider whose keys the server takes without a custom endpoint.
///
/// The list is fixed, because the server repeats the provider of a refused request in its error answer. A free
/// text field could send a key there by mistake.
public struct KeyProvider: Hashable, Identifiable, Sendable {
    /// The name in the API.
    public let id: String
    /// The brand name. It is the same in each language.
    public let name: String

    /// The name of any provider. A custom endpoint from another client has one that the list does not know.
    static func name(of id: String) -> String { all.first { $0.id == id }?.name ?? id }

    /// The same providers, names and order as on the web. A test compares them with the web and the server.
    public static let all = [
        KeyProvider(id: "openrouter", name: "OpenRouter"),
        KeyProvider(id: "openai", name: "OpenAI"),
        KeyProvider(id: "anthropic", name: "Anthropic"),
        KeyProvider(id: "google", name: "Google Gemini"),
        KeyProvider(id: "xai", name: "SpaceXAI (Grok)"),
        KeyProvider(id: "groq", name: "Groq"),
        KeyProvider(id: "deepseek", name: "DeepSeek"),
        KeyProvider(id: "together", name: "Together AI"),
        KeyProvider(id: "mistral", name: "Mistral"),
        KeyProvider(id: "moonshot", name: "Moonshot (Kimi)"),
        KeyProvider(id: "cohere", name: "Cohere"),
        KeyProvider(id: "fireworks", name: "Fireworks AI"),
        KeyProvider(id: "cerebras", name: "Cerebras"),
        KeyProvider(id: "novita", name: "Novita AI"),
        KeyProvider(id: "deepinfra", name: "DeepInfra"),
        KeyProvider(id: "sambanova", name: "SambaNova"),
        KeyProvider(id: "nebius", name: "Nebius AI Studio"),
        KeyProvider(id: "minimax", name: "MiniMax"),
        KeyProvider(id: "zai", name: "Z.AI (GLM)"),
        KeyProvider(id: "meta", name: "Meta Llama"),
        KeyProvider(id: "gmi", name: "GMI Cloud"),
        KeyProvider(id: "crusoe", name: "Crusoe"),
        KeyProvider(id: "friendliai", name: "FriendliAI"),
        KeyProvider(id: "morph", name: "Morph"),
    ]
}
