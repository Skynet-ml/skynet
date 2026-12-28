import Foundation

/// The companies that the consent text names. A company name has no translation.
enum AIConsentProviders {
    /// Examples: OpenRouter picks the company for each request, and its list changes.
    static let cloud = ["Anthropic", "OpenAI", "Google", "DeepSeek", "Mistral"]

    /// Each provider that takes a person's own key. `test_ai_consent.py` compares it with the server's list.
    static let ownKey = [
        "OpenRouter", "OpenAI", "Anthropic", "Google Gemini", "SpaceXAI (Grok)", "Groq", "DeepSeek", "Together AI",
        "Mistral", "Moonshot (Kimi)", "Cohere", "Fireworks AI", "Cerebras", "Novita AI", "DeepInfra", "SambaNova",
        "Nebius AI Studio", "MiniMax", "Z.AI (GLM)", "Meta Llama", "GMI Cloud", "Crusoe", "FriendliAI", "Morph",
    ]

    static func text(_ names: [String], locale: Locale) -> String {
        names.formatted(.list(type: .and).locale(locale))
    }
}
