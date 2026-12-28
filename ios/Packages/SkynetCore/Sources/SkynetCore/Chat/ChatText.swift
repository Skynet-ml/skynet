import Foundation

// Which text of the app's catalog says what a chat shows. The view reads the text. The server's own text
// for an error stays out: it is English only, and it can name prices.

private let prefix = "mobile.chat."

extension ChatFailure {
    public var textKey: String {
        switch self {
        case .unreachable: "errors.network"
        case .unreadable: "errors.generic"
        case let .refused(status, _):
            switch status {
            case 401: "errors.session_expired"
            case 403: "errors.forbidden"
            case 404: "errors.not_found"
            case 429: "errors.rate_limit"
            case 500...: "errors.server"
            default: "errors.generic"
            }
        }
    }
}

private func chatStaleTextKey(
    _ phase: ChatPhase, hasNetwork: Bool, isOffline: Bool, _ failure: ChatFailure?
) -> String? {
    guard phase == .ready, hasNetwork else { return nil }
    return (isOffline ? .unreachable : failure)?.textKey
}

extension ChatModel.State {
    /// Why the chat is not up to date. Nil with no network, because the shell's banner says that, and before the
    /// first content, because the reason then takes its place.
    public var staleTextKey: String? {
        chatStaleTextKey(phase, hasNetwork: hasNetwork, isOffline: isOffline, failure)
    }
}

// MARK: The list

extension ChatListModel.State {
    /// What the list shows below its search field.
    public enum Content: Sendable, Equatable {
        case loading
        case failed(ChatFailure)
        /// The person has no chats.
        case empty
        /// The search found nothing.
        case noMatch
        case chats([ChatSummary])
    }

    public var content: Content {
        switch phase {
        case .loading: return .loading
        case let .failed(failure): return .failed(failure)
        case .ready, .notFound: break
        }
        if !chats.isEmpty { return .chats(chats) }
        // The empty answer can belong to the search before this one. A quiet read of the same search keeps it.
        let query = ChatListModel.trimmed(search, to: ChatListModel.longestSearch)
        if isLoading, query != answeredSearch { return .loading }
        return query.isEmpty ? .empty : .noMatch
    }

    /// As in a chat.
    public var staleTextKey: String? {
        chatStaleTextKey(phase, hasNetwork: hasNetwork, isOffline: isOffline, failure)
    }
}

extension ChatListNotice {
    public var textKey: String {
        switch (failure, action) {
        case (.refused(403, _), _): "errors.forbidden"
        case (.refused(404, _), _): "errors.not_found"
        case (_, .rename): "\(prefix)rename.failed"
        case (_, .delete): "\(prefix)delete.failed"
        }
    }
}

extension ChatSummary.Activity {
    /// Nil for a chat that does nothing.
    public var textKey: String? { self == .idle ? nil : "\(prefix)activity.\(rawValue)" }
}

// MARK: The transcript

extension ChatEnding {
    public var textKey: String {
        switch self {
        case .cut: return "\(prefix)end.cut"
        case .lost: return "\(prefix)end.lost"
        case .unanswered: return "\(prefix)end.unanswered"
        case let .failed(code):
            return switch code {
            case "billing.insufficient_funds": "\(prefix)end.balance"
            case "capacity": "\(prefix)end.busy"
            case "provider_quota": "\(prefix)end.provider"
            case "context_too_long": "\(prefix)end.too_long"
            default: "\(prefix)end.failed"
            }
        }
    }

    public var isError: Bool {
        if case .failed = self { true } else { false }
    }

    /// What a tap on "Try again" can do.
    public enum Retry: Sendable, Equatable {
        /// Load the chat again: the answer can be on the server.
        case load
        /// Send the message again.
        case send
    }

    /// Nil for a cut answer: a person who stopped it wants no second one.
    public var retry: Retry? {
        switch self {
        case .cut: nil
        case .lost: .load
        case .failed, .unanswered: .send
        }
    }
}

extension ChatNotice {
    /// The app's own words for a notice with no text; nil when it has none.
    public var textKey: String? {
        if limit != nil { return "\(prefix)end.provider" }
        return ["compaction", "session_restarted", "approval_ended"].contains(kind) ? "\(prefix)notice.\(kind)" : nil
    }
}

extension ChatTodoStep.Status {
    public var textKey: String {
        switch self {
        case .pending: "\(prefix)todos.pending"
        case .inProgress: "\(prefix)todos.active"
        case .completed: "\(prefix)todos.completed"
        }
    }
}

/// The start of the sandbox in one line: the step that runs or that failed. Nil when nothing needs a line.
public struct ChatStart: Sendable, Equatable {
    public let textKey: String
    public let hasFailed: Bool

    public init?(_ steps: [ChatStartStep]) {
        // The two traffic steps say why the sandbox stopped, and they are whole sentences.
        let stopped = steps.first { $0.id.hasPrefix("traffic") }
        let failed = steps.first { $0.state == "failed" }
        guard let step = stopped ?? failed ?? steps.first(where: { $0.state == "active" }) else { return nil }
        textKey = "\(prefix)start.\(step.id)"
        hasFailed = stopped != nil || failed != nil
    }
}

extension ChatWork {
    /// What the agent does now, for the row of a turn that runs.
    public var current: Item? { isRunning ? items.last : nil }
}

extension ChatToolRow.State {
    public var textKey: String {
        switch self {
        case .writing: "\(prefix)state.writing"
        case .running: "\(prefix)state.running"
        case .waiting: "\(prefix)state.waiting"
        case .inBackground: "\(prefix)state.background"
        case .done: "\(prefix)state.done"
        case .failed: "\(prefix)state.failed"
        case .stopped: "\(prefix)state.stopped"
        case .declined: "\(prefix)state.declined"
        }
    }
}

/// The tools that the app has words for. Any other tool shows its own name.
public enum ChatToolKind: String, Sendable, CaseIterable {
    case read, list, search, web, edit, run, code, image, agent

    public var textKey: String { "\(prefix)tool.\(rawValue)" }

    private static let kinds: [String: ChatToolKind] = [
        "command": .run, "file_read": .read, "file_change": .edit, "web_search": .web, "subagent": .agent,
        "image_generation": .image, "code": .code,
    ]

    /// The names of the web's `tool-meta.ts`.
    private static let tools: [String: ChatToolKind] = [
        "read_repo_file": .read, "get_file_contents": .read, "fetch_url": .read, "crawl_site": .read,
        "read_scratch_file": .read, "read_file": .read, "list_repo_folder": .list, "list_scratch_files": .list,
        "search_code": .search, "search_repositories": .search, "search_commits": .search, "search_docs": .search,
        "web_search": .web, "write_scratch_file": .edit, "edit_scratch_file": .edit, "edit_workspace_file": .edit,
        "write_workspace_file": .edit, "exec_command": .run, "run_code": .code, "subagent": .agent,
    ]

    init?(_ call: ChatToolCall) {
        guard let kind = call.kind.flatMap({ Self.kinds[$0] }) ?? Self.tools[call.tool] else { return nil }
        self = kind
    }
}

extension ChatToolRow {
    /// Nil for a tool that the app has no words for: `plainName` then names it.
    public var kind: ChatToolKind? { ChatToolKind(call) }

    /// What the call works on, in one line: a path, a command or a question to a search.
    public var target: String? {
        wholeTarget.map { $0.count > 80 ? "\($0.prefix(80))…" : $0 }
    }

    private var wholeTarget: String? {
        for name in ["path", "file_path", "cmd", "command", "query", "pattern", "url", "task", "title", "name"] {
            guard let line = call.arguments[name]?.string?.split(whereSeparator: \.isNewline).first else { continue }
            return String(line)
        }
        return nil
    }
}

extension ChatToolRow {
    /// The language for the colors of `result`: a word that a code block takes, or empty.
    public var resultLanguage: String {
        if call.result != .null, call.result.string.map({ $0.jsonOnMoreLines != nil }) ?? true { return "json" }
        // Only the result of a read is the text of the file that the call names.
        guard kind == .read, let target = wholeTarget else { return "" }
        return Self.language(ofFile: target)
    }

    /// The endings of files that a code block has colors for. It shows any other word as its title, so
    /// `example.com` or `v1.2` must not give one.
    static let languageEndings: Set<String> = [
        "py", "js", "jsx", "mjs", "cjs", "ts", "tsx", "swift", "json", "jsonc", "json5", "yaml", "yml", "toml", "ini",
        "sh", "bash", "zsh", "sql", "go", "rs", "c", "h", "cc", "cpp", "hpp", "java", "cs", "kt", "css", "scss",
        "less", "html", "xml", "svg", "vue", "diff", "patch",
    ]

    private static func language(ofFile target: String) -> String {
        var path = target[...]
        if let scheme = path.range(of: "://") {
            let address = path[scheme.upperBound...].prefix { $0 != "?" && $0 != "#" }
            // The host is no file.
            guard let host = address.firstIndex(of: "/") else { return "" }
            path = address[host...]
        }
        let name = path.split(omittingEmptySubsequences: false) { $0 == "/" || $0 == "\\" }.last ?? ""
        // A name that begins with its only dot, such as ".env", has no ending.
        guard let dot = name.lastIndex(of: "."), dot > name.startIndex else { return "" }
        let ending = name[name.index(after: dot)...].lowercased()
        return languageEndings.contains(ending) ? ending : ""
    }
}

/// The change of one file as a view of a unified diff takes it. The programs behind the chat write the change in
/// more than one form, and some give no text at all.
public struct ChatPatch: Equatable, Sendable {
    /// A unified diff that always names the file. Without hunks it says only what happened to the file.
    public let unified: String
    /// The change as written, when it is no unified diff.
    public let raw: String?

    public init(_ change: ChatFileChange) {
        let diff = change.diff
        let lines = diff.split(separator: "\n", omittingEmptySubsequences: false).lazy
        let hasHunk = lines.contains { $0.hasPrefix("@@ ") }
        // The file that a header names comes first in each form that has one.
        let start = lines.first { !$0.isEmpty } ?? ""
        if start.hasPrefix("diff --git ") || (start.hasPrefix("--- ") && lines.contains { $0.hasPrefix("+++ ") }) {
            (unified, raw) = (diff, nil)
        } else if hasHunk {
            (unified, raw) = (Self.header(change) + diff, nil)
        } else {
            (unified, raw) = (Self.header(change), diff.allSatisfy(\.isWhitespace) ? nil : diff)
        }
    }

    private static func header(_ change: ChatFileChange) -> String {
        let (path, old) = (change.path, change.oldPath ?? change.path)
        return switch change.change {
        case "add": "diff --git \nnew file mode 100644\n--- /dev/null\n+++ b/\(path)\n"
        case "delete": "diff --git \ndeleted file mode 100644\n--- a/\(path)\n+++ /dev/null\n"
        case "copy": "diff --git \ncopy from \(old)\ncopy to \(path)\n"
        case _ where old != path: "diff --git \nrename from \(old)\nrename to \(path)\n"
        default: "--- a/\(path)\n+++ b/\(path)\n"
        }
    }
}

/// A text for one view. One view with a text of many screens stops the app, so a long one shows its start.
public struct ChatShownText: Sendable, Equatable {
    public static let limit = 20_000

    public let text: String
    public let isCut: Bool

    public init(_ text: String) {
        isCut = text.utf8.count > Self.limit && text.count > Self.limit
        self.text = isCut ? String(text.prefix(Self.limit)) : text
    }
}

extension ChatMessage.Part {
    /// The first line that says what a thought is about.
    public var headline: String? {
        let line = (summary ?? text).split(whereSeparator: \.isNewline).first.map(String.init) ?? ""
        let plain = line.replacing("**", with: "").trimmingCharacters(in: .whitespaces)
        // It is a title: the step itself shows the whole text.
        return plain.isEmpty ? nil : plain.count > 200 ? "\(plain.prefix(200))…" : plain
    }
}

/// The work time with its two largest units.
public func chatDuration(_ seconds: Double, locale: Locale) -> String {
    Duration.seconds(max(0, seconds).rounded(.down)).formatted(
        .units(allowed: [.days, .hours, .minutes, .seconds], width: .abbreviated, maximumUnitCount: 2)
            .locale(locale))
}

/// Keeps a path, a command or an id in its own order inside right-to-left text.
public func chatLeftToRight(_ text: String) -> String { "\u{2066}\(text)\u{2069}" }
