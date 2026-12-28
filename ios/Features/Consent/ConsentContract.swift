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

/// A page of `GET /optimizations`.
struct WorkRunPage: Decodable {
    struct Run: Decodable {
        let id: String
        private enum CodingKeys: String, CodingKey { case id = "optimization_id" }
    }

    let items: [Run]
}

/// A row of `GET /agent/conversations`.
struct ChatRowAnswer: Decodable {
    let id: String
    let activity: String
    /// The turn that runs now. A server without the turn log (SKY-1699) does not send it.
    let turnID: String?

    private enum CodingKeys: String, CodingKey {
        case id, activity
        case turnID = "turn_id"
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

    /// The person's own runs with one status, newest first.
    static func runs(status: String, limit: Int, offset: Int) -> Self {
        Self(method: "GET", path: "/optimizations?status=\(status)&limit=\(limit)&offset=\(offset)")
    }

    static func chats(limit: Int, offset: Int) -> Self {
        Self(method: "GET", path: "/agent/conversations?previews=false&limit=\(limit)&offset=\(offset)")
    }

    static func cancelRun(_ id: String) -> Self {
        let segment = id.addingPercentEncoding(withAllowedCharacters: .alphanumerics.union(["-", "_"])) ?? ""
        return Self(method: "POST", path: "/optimizations/\(segment)/cancel")
    }

    /// The server also takes a turn's id in place of the key that only the sender of the message knows (SKY-1714).
    /// It answers 204 to each key, so only the next list tells if the turn ended.
    static func stopTurn(_ id: String) -> Self {
        json("POST", "/optimizations/generalist-agent/stop", ["steer_key": "turn:\(id)"])
    }

    private static func json(_ method: String, _ path: String, _ body: some Encodable) -> Self {
        // Numbers and strings always encode.
        Self(method: method, path: path, body: try? JSONEncoder().encode(body))
    }
}
