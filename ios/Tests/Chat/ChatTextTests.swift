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

    /// The words of the composer, its cards and the settings of a new chat.
    private static let composerKeys = [
        "placeholder", "send", "steer", "stop", "check", "more", "chips", "compact.action", "attach",
        "attach.photos", "attach.files", "again.action", "again.steer", "again.new_chat",
        "reason.files_during_turn", "reason.other_device", "reason.too_long", "reason.uploading",
        "reason.failed_file", "reason.compacting", "notice.not_confirmed", "notice.not_found",
        "notice.not_sent", "notice.newer", "notice.sent_before", "notice.stop_failed",
        "notice.take_back_failed", "notice.take_back_unsure", "notice.already_read", "notice.returned",
        "notice.returned_unsure", "notice.note_too_long", "notice.too_many_files",
        "notice.files_not_seen", "notice.nothing_to_compact", "notice.compact_failed", "file.uploading",
        "file.too_large", "file.unsupported", "file.failed", "file.remove", "file.storage_full",
        "steer.take_back", "steer.waiting", "approval.confirm_for_chat", "approval.confirm",
        "approval.sent", "approval.end.approved", "approval.end.declined",
        "approval.end.approved_elsewhere", "approval.end.declined_elsewhere", "approval.end.expired",
        "approval.end.turn_ended", "approval.secret_on_computer", "approval.once", "approval.for_chat",
        "approval.decline", "approval.once_with_note", "approval.keep_denied", "approval.approve_anyway",
        "approval.decline_note", "approval.once_note", "approval.failed", "approval.auto_denied",
        "approval.unsandboxed", "approval.push_runs_ci", "approval.cut", "approval.title.command",
        "approval.title.code", "approval.title.pull_request", "approval.title.network_host",
        "approval.title.secret", "approval.title.launch", "approval.title.file_change",
        "approval.title.file_read", "approval.title.mcp_tool", "approval.title.other",
        "approval.pull.repository", "approval.pull.branch", "approval.pull.base", "approval.pull.files",
        "approval.pull.title", "approval.pull.body", "approval.pull.diff", "question.skip",
        "question.other", "question.many", "question.submit", "repository.none", "repository.cost",
        "repository.label", "repository.search", "repository.empty", "branch.default", "branch.label",
        "environment.label", "environment.default", "github.not_connected", "github.expired",
        "model.label", "model.auto", "effort.label", "effort.default", "effort.none", "effort.minimal",
        "effort.low", "effort.medium", "effort.high", "effort.xhigh", "effort.max", "trust.label",
        "trust.supervised", "trust.auto_accept_edits", "trust.auto", "trust.full_access",
        "trust.supervised.text", "trust.auto_accept_edits.text", "trust.auto.text",
        "trust.full_access.text",
    ].map { "mobile.composer.\($0)" }

    private static let keys: [String] =
        endings.map(\.textKey) + toolStates.map(\.textKey) + failures.map(\.textKey) + todoStates.map(\.textKey)
        + ChatToolKind.allCases.map(\.textKey) + screenKeys + composerKeys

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
        let chatTexts = texts.filter {
            $0.key.hasPrefix("mobile.chat.") || $0.key.hasPrefix("mobile.composer.")
        }
        #expect(!chatTexts.isEmpty)
        for (key, value) in chatTexts {
            // `%1$@` is a placeholder and not a price.
            let text = value.replacing(/%[0-9]+\$/, with: "%")
            for word in ["add funds", "add credit", "top up", "buy", "price", "http", "$"] {
                #expect(!text.lowercased().contains(word), "\(key)")
            }
        }
    }
}
