import Foundation
import SkynetCore
import Testing
@testable import Skynet

/// Checks the texts that the logic names against the texts that the built app holds.
@Suite struct ChatTextTests {
    private static let endings: [ChatEnding] =
        [.cut, .lost, .unanswered]
        + [nil, "billing.insufficient_funds", "capacity", "provider_quota", "context_too_long"]
        .map { .failed(code: $0) }

    private static let toolStates: [ChatToolRow.State] = [
        .writing, .running, .waiting, .inBackground, .done, .failed, .stopped, .declined,
    ]

    private static let failures: [ChatFailure] =
        [.unreachable, .unreadable] + [401, 403, 404, 418, 429, 500].map { .refused(status: $0, code: nil) }

    private static let todoStates: [ChatTodoStep.Status] = [.pending, .inProgress, .completed]

    private static let screenKeys = [
        "search", "untitled", "pinned", "activity.working", "activity.waiting", "empty_title", "empty_text",
        "no_match.title", "no_match.body", "rename.action", "rename.title", "rename.failed",
        "delete.action", "delete.title", "delete.body", "delete.failed", "none", "older", "new", "reconnecting",
        "you", "work.running", "work.ended", "work.show", "work.hide", "thinking", "plan", "compaction", "unknown",
        "todos.title", "todos.cut", "start.repository", "start.setup", "start.sandbox", "start.agent",
        "start.traffic", "start.traffic_unknown", "detail.state", "detail.input", "detail.result", "detail.files",
        "detail.cut", "notice.compaction",
    ].map { "mobile.chat.\($0)" }

    private static let keys: [String] =
        endings.map(\.textKey) + toolStates.map(\.textKey) + failures.map(\.textKey) + todoStates.map(\.textKey)
        + ChatToolKind.allCases.map(\.textKey) + screenKeys

    @Test(arguments: ["en", "he", "ar"]) func eachKeyHasAText(language: String) throws {
        let path = try #require(Bundle.main.path(forResource: language, ofType: "lproj"))
        let bundle = try #require(Bundle(path: path))
        for key in Self.keys {
            #expect(bundle.localizedString(forKey: key, value: "missing", table: nil) != "missing", "\(key)")
        }
    }

    @Test func noTextSendsThePersonToPay() throws {
        let file = try #require(
            Bundle.main.url(
                forResource: "Localizable", withExtension: "strings", subdirectory: nil, localization: "en"))
        let texts = try #require(NSDictionary(contentsOf: file) as? [String: String])
        let chatTexts = texts.filter { $0.key.hasPrefix("mobile.chat.") }
        #expect(!chatTexts.isEmpty)
        for (key, value) in chatTexts {
            // `%1$@` is a placeholder and not a price.
            let text = value.replacing(/%[0-9]+\$/, with: "%")
            for word in ["add funds", "add credit", "top up", "buy", "http", "$"] {
                #expect(!text.lowercased().contains(word), "\(key)")
            }
        }
    }
}
