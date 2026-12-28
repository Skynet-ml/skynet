import Foundation
import Observation
import SkynetCore

/// Gives the state of the run setup to SwiftUI. All decisions are in SkynetCore.
@MainActor
@Observable
final class RunSetupScreenModel {
    let flow: RunSetupFlow
    let chat: RunSetupChatStore
    private(set) var state: RunSetupFlow.State
    private(set) var gitHub: GitHubConnectModel.State
    private(set) var picker: RepositoryPickerModel.State
    /// `nil` until the first review.
    private(set) var review: RunSetupReviewModel.State?

    @ObservationIgnored private let starts: RunSetupStarts
    @ObservationIgnored private weak var seenReview: RunSetupReviewModel?

    /// - Parameters:
    ///   - conversationID: A chat that already has a setup: a copy of a run, a start with an open result, or a
    ///     setup that is not ready.
    ///   - opensChat: The setup is not ready, so its chat opens.
    ///   - consent: Asks before the first message and before the start. Nil asks nothing.
    init(
        connection: any RunSetupConnection, callback: GitHubCallback, sheet: any GitHubSignInSheet,
        chat: RunSetupChatStore, starts: RunSetupStarts, conversationID: String? = nil,
        opensChat: Bool = false, consent: AIConsentPrompt? = nil
    ) {
        let store = starts.store
        self.starts = starts
        self.chat = chat
        let gitHub = GitHubConnectModel(connection: connection, callback: callback, sheet: sheet)
        let picker = RepositoryPickerModel(connection: connection, recent: store.recent)
        flow = RunSetupFlow(
            gitHub: gitHub, picker: picker, chat: chat, connection: connection, store: store,
            conversationID: conversationID, opensChat: opensChat
        ) { id, pick in
            RunSetupReviewModel(
                conversationID: id, connection: connection, writer: store.writer, store: store, pick: pick,
                pendingStart: store.pendingStarts[id])
        }
        if let consent {
            flow.requireConsent = { await consent.requireConsent(wasRefused: $0) }
        }
        // Weak: the page of the chat can stay longer than the setup.
        chat.setup = { [weak flow] state in
            guard let flow else { throw CancellationError() }
            return try await flow.agentFields(state)
        }
        state = flow.state
        self.gitHub = gitHub.state
        self.picker = picker.state
        gitHub.onChange = { [weak self] in self?.gitHub = $0 }
        picker.onChange = { [weak self] in self?.show($0) }
        flow.onChange = { [weak self] in self?.show($0) }
    }

    private func show(_ picker: RepositoryPickerModel.State) {
        if picker.recent != self.picker.recent { starts.store.recent = picker.recent }
        self.picker = picker
    }

    private func show(_ state: RunSetupFlow.State) {
        self.state = state
        guard flow.review !== seenReview else { return }
        seenReview?.onChange = nil
        seenReview = flow.review
        review = flow.review?.state
        // A start goes on when this screen is gone, and `starts` still hears of it.
        flow.review?.follow(by: starts) { [weak self] in self?.review = $0 }
    }
}
