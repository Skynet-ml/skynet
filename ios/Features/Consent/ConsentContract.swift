import Foundation
import SkynetCore

// The routes and the JSON of the consent and of the reports, by hand. The generated types replace this file later.

/// The answer of each `/ai-consent` route.
struct AIConsentAnswer: Decodable {
    /// The version of the text that the server wants.
    let textVersion: Int
    let accepted: Bool

    private enum CodingKeys: String, CodingKey {
        case textVersion = "text_version"
        case accepted
    }
}

/// The codes of the refusals that these screens handle.
enum ConsentCode {
    /// A route that starts model work needs the consent.
    static let required = "ai_consent.required"
    static let textOutdated = "ai_consent.text_outdated"
}

extension SessionRequest {
    static let readAIConsent = Self(method: "GET", path: "/ai-consent")
    static let withdrawAIConsent = Self(method: "DELETE", path: "/ai-consent")

    static func acceptAIConsent(version: Int) -> Self {
        json("PUT", "/ai-consent", ["text_version": version])
    }

    static func reportAnswer(messageID: Int, reason: ContentReportReason, note: String) -> Self {
        struct Body: Encodable {
            let message_id: Int
            let reason: String
            let note: String?
        }
        return json(
            "POST", "/content-reports",
            Body(message_id: messageID, reason: reason.rawValue, note: note.isEmpty ? nil : note))
    }

    private static func json(_ method: String, _ path: String, _ body: some Encodable) -> Self {
        // Numbers and strings always encode.
        Self(method: method, path: path, body: try? JSONEncoder().encode(body))
    }
}
