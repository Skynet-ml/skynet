/// What the newest turn did to the setup. The server saves the agent's fields before the tool's result comes here.
public struct RunSetupTurn: Sendable, Equatable {
    public enum Reason: Sendable, Equatable {
        /// Only an open page of the web app can save this field.
        case needsWeb
        case otherDevice
        /// The setup became a run, or a person deleted it.
        case ended
        case storageFull
        case failed
    }

    public struct Unsaved: Sendable, Equatable {
        /// The setup agent's name of the field.
        let field: String
        let reason: Reason
    }

    /// The turn runs, or nobody knows yet how it ended.
    public private(set) var isWorking: Bool
    public private(set) var unsaved: [Unsaved] = []

    init(_ chat: ChatModel.State) {
        isWorking = chat.isWorking || chat.hasLostTurn
        for row in chat.rows {
            switch row.content {
            // A message into the running turn starts no turn.
            case let .user(message) where !message.isSteer: unsaved = []
            case let .work(work):
                for case let .tool(tool) in work.items { read(tool) }
            default: break
            }
        }
    }

    private mutating func read(_ tool: ChatToolRow) {
        // A script can make changes by its own calls.
        tool.children.forEach { read($0) }
        guard let answer = tool.call.result.object?["setup_draft"]?.object else { return }
        func names(_ key: String) -> [String] { (answer[key]?.array ?? []).compactMap(\.string) }
        let skipped = names("skipped")
        unsaved.removeAll { (names("fields") + skipped).contains($0.field) }
        let reason = Self.reason(answer["reason"]?.string, code: answer["code"]?.string)
        unsaved += skipped.map { Unsaved(field: $0, reason: reason) }
    }

    private static func reason(_ name: String?, code: String?) -> Reason {
        switch name {
        case nil: .needsWeb
        case "locked": .otherDevice
        case "submitting", "deleted": .ended
        default: RunSetupProblem(.refused(status: 0, code: code)) == .storageFull ? .storageFull : .failed
        }
    }
}

extension ChatModel.State {
    /// The end of the newest turn is not here, so it can have changes that nobody saw. The next load brings them.
    var hasLostTurn: Bool { turnRows.last?.content == .ending(.lost) }
}
