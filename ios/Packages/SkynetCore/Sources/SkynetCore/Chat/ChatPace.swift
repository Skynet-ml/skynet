import Foundation

/// The clock of the chat models. Tests replace it.
public struct ChatPace: Sendable {
    var now: @Sendable () -> Date
    var sleep: @Sendable (_ seconds: Double) async throws -> Void

    public static let live = ChatPace(now: { Date() }, sleep: { try await Task.sleep(for: .seconds($0)) })

    /// How often a list or a quiet chat asks for news, the same as on the web. No stream tells of a new turn.
    static let quiet: Double = 15
    /// The same for a turn that runs but that nobody can follow.
    static let unseenTurn: Double = 5
    /// The wait after the last key of a search.
    static let typing: Double = 0.3
}

public enum ChatPhase: Sendable, Equatable {
    case loading
    case ready
    /// The first load failed and there is nothing to show.
    case failed(ChatFailure)
    /// The chat is deleted, or the person may not open it.
    case notFound
}

extension ChatFailure {
    /// A sender can throw anything when it gets no answer.
    init(_ error: any Error) {
        self = error as? ChatFailure ?? .unreachable
    }

    var isNotFound: Bool {
        if case let .refused(status, _) = self { return (status == 403 || status == 404) && !isPageGone }
        return false
    }

    /// The chat is there, but not the message that a page of it must end before.
    var isPageGone: Bool {
        if case .refused(_, "agent.conversation.message_not_found") = self { true } else { false }
    }
}
