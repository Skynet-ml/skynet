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

    @ObservationIgnored private let store: RunSetupStore
    @ObservationIgnored private weak var seenReview: RunSetupReviewModel?

    /// - Parameter conversationID: A chat that already has a setup: a copy of a run, or a start with an
    ///   open result from `store.pendingStarts`.
    init(
        connection: any RunSetupConnection, callback: GitHubCallback, sheet: any GitHubSignInSheet,
        chat: RunSetupChatStore, store: RunSetupStore, conversationID: String? = nil
    ) {
        self.store = store
        self.chat = chat
        let gitHub = GitHubConnectModel(connection: connection, callback: callback, sheet: sheet)
        let picker = RepositoryPickerModel(connection: connection, recent: store.recent)
        flow = RunSetupFlow(gitHub: gitHub, picker: picker, chat: chat, conversationID: conversationID) { id in
            RunSetupReviewModel(
                conversationID: id, connection: connection, writer: store.writer,
                pendingStart: store.pendingStarts[id])
        }
        state = flow.state
        self.gitHub = gitHub.state
        self.picker = picker.state
        gitHub.onChange = { [weak self] in self?.gitHub = $0 }
        picker.onChange = { [weak self] in self?.show($0) }
        flow.onChange = { [weak self] in self?.show($0) }
    }

    private func show(_ picker: RepositoryPickerModel.State) {
        if picker.recent != self.picker.recent { store.recent = picker.recent }
        self.picker = picker
    }

    private func show(_ state: RunSetupFlow.State) {
        self.state = state
        guard flow.review !== seenReview else { return }
        seenReview?.onChange = nil
        seenReview = flow.review
        review = flow.review?.state
        guard let model = flow.review else { return }
        let id = model.conversationID
        var kept = model.state.pendingStart
        model.onChange = { [weak self, store] state in
            // The start is on the disk before the request goes out. Only a change is written: a late answer
            // must not bring back a value that the sign-out removed.
            if state.pendingStart != kept {
                kept = state.pendingStart
                store.keep(kept, conversationID: id)
            }
            self?.review = state
        }
    }
}
