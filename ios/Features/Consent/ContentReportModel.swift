import Foundation
import Observation
import SkynetCore

/// What is wrong with an answer. The raw value is the server's word.
enum ContentReportReason: String, CaseIterable, Identifiable {
    case harmful, offensive, inaccurate, other

    var id: Self { self }
    var textKey: String { "mobile.report.\(rawValue)" }
}

/// The stored cloud answer that a person reports. A live answer has no id yet, so it has no target.
struct ContentReportTarget: Identifiable, Hashable {
    let messageID: Int

    var id: Int { messageID }
}

/// One report of a bad AI answer. A repeat is safe: the server keeps one report for each person and answer.
@MainActor @Observable
final class ContentReportModel {
    /// The server counts Unicode scalars.
    nonisolated static let noteLimit = 1000

    var reason: ContentReportReason?
    var note = ""
    private(set) var isSending = false
    private(set) var isSent = false
    /// The key of the text to show, never the server's text.
    private(set) var failureKey: String?

    var canSend: Bool { reason != nil && !isSending && !isSent }

    private let target: ContentReportTarget
    private let client: SignedInClient

    init(target: ContentReportTarget, client: SignedInClient) {
        self.target = target
        self.client = client
    }

    func send() async {
        guard canSend, let reason else { return }
        isSending = true
        failureKey = nil
        let words = note.trimmingCharacters(in: .whitespacesAndNewlines)
        let text = String(String.UnicodeScalarView(words.unicodeScalars.prefix(Self.noteLimit)))
        do {
            let response = try await client.send(
                .reportAnswer(messageID: target.messageID, reason: reason, note: text))
            switch response.status {
            case 204: isSent = true
            case 404: failureKey = "mobile.report.not_found"
            case 429: failureKey = "mobile.report.too_many"
            default: failureKey = RequestFailure(response).textKey
            }
        } catch {
            if !Task.isCancelled { failureKey = RequestFailure(thrown: error).textKey }
        }
        isSending = false
    }
}
