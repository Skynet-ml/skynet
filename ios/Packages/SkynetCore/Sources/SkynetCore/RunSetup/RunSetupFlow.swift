import Foundation

/// What the setup agent gets from the goal step.
public struct RunSetupBrief: Sendable, Equatable {
    public let pick: RunSetupPick
    public let goal: String
    public let measure: String
}

/// The chat of one setup. It shows its own failures, and it alone repeats a send that got no answer.
@MainActor
public protocol RunSetupChat: AnyObject {
    /// Sends the first message of a new chat. Returns the id of the chat, or `nil` while the server did not
    /// name it. The id can come later, by `RunSetupFlow.chatBegan`.
    func begin(_ brief: RunSetupBrief) async -> String?

    /// The person picked another repository, so the next setup needs another chat.
    func leave()
}

/// The five steps from an idea to a run.
@MainActor
public final class RunSetupFlow {
    public enum Step: Int, Sendable, Equatable, CaseIterable {
        case connect, repository, goal, review, start
    }

    public struct State: Sendable, Equatable {
        /// The connection to GitHub is not there. The flow goes back to the same step after it.
        var needsGitHub = true
        var place = Step.repository
        public var step: Step { needsGitHub ? .connect : place }
        public internal(set) var goal = ""
        public internal(set) var measure = ""
        /// The goal step shows the chat, also while its first message is on its way or got no answer.
        public internal(set) var hasChat = false
        /// The chat of this setup, once the server has it.
        public internal(set) var conversationID: String?
        /// How the agent's changes come into the setup.
        public internal(set) var patches = RunSetupPatches.State()
        /// The app opens this run.
        public internal(set) var startedRunID: String?

        public var canSendGoal: Bool {
            !hasChat && [goal, measure].allSatisfy { $0.contains { !$0.isWhitespace } }
        }

        /// The review shows the stored setup, so it waits until all changes of the agent are there.
        public var canOpenReview: Bool { conversationID != nil && patches.isDone }
    }

    public private(set) var state = State() {
        didSet { onChange?(state) }
    }
    public var onChange: ((State) -> Void)?

    public let gitHub: GitHubConnectModel
    public let picker: RepositoryPickerModel
    /// `nil` until the first review.
    public private(set) var review: RunSetupReviewModel? {
        // The view connects itself to a new review here, before the review opens.
        didSet { onChange?(state) }
    }

    private let chat: any RunSetupChat
    private let makePatches: (String, RunSetupPick?) -> RunSetupPatches
    private var patches: RunSetupPatches?
    private let makeReview: (String) -> RunSetupReviewModel
    private var pick: RunSetupPick?
    private var chatNumber = 0

    /// - Parameters:
    ///   - conversationID: A chat that already has a setup, such as a copy of a run or a start with an open
    ///     result. The flow then begins at the review.
    ///   - opensChat: The setup is not ready, so the flow begins at the chat.
    public init(
        gitHub: GitHubConnectModel, picker: RepositoryPickerModel, chat: any RunSetupChat,
        conversationID: String? = nil, opensChat: Bool = false,
        makePatches: @escaping (String, RunSetupPick?) -> RunSetupPatches,
        makeReview: @escaping (String) -> RunSetupReviewModel
    ) {
        self.gitHub = gitHub
        self.picker = picker
        self.chat = chat
        self.makePatches = makePatches
        self.makeReview = makeReview
        if let conversationID {
            state.conversationID = conversationID
            state.hasChat = true
            state.place = opensChat ? .goal : .review
            followPatches(conversationID)
        }
        gitHub.onConnected = { [weak self] in self?.connected() }
        picker.onNeedsGitHub = { [weak self] in self?.lostGitHub() }
    }

    public func begin() async {
        if state.place == .review, let id = state.conversationID {
            prepareReview(id)
            // Only the same start can go out again, and the server finds its run without GitHub.
            if review?.state.pendingStart != nil { return connected() }
        }
        await gitHub.check()
    }

    // MARK: Steps

    public func confirmRepository() {
        guard state.step == .repository, let pick = picker.state.pick else { return }
        picker.remember(pick)
        if pick != self.pick {
            // Another repository is another task, so it gets its own chat.
            dropChat()
            self.pick = pick
        }
        state.place = .goal
    }

    public func setGoal(_ goal: String, measure: String) {
        state.goal = goal
        state.measure = measure
    }

    public func sendGoal() async {
        guard state.step == .goal, state.canSendGoal, let pick else { return }
        chatNumber += 1
        let number = chatNumber
        state.hasChat = true
        let id = await chat.begin(RunSetupBrief(pick: pick, goal: state.goal, measure: state.measure))
        // The person can pick another repository during the send.
        if number == chatNumber, let id { chatBegan(id) }
    }

    /// The server has the chat now. After a lost answer, the chat finds this out by itself.
    public func chatBegan(_ id: String) {
        guard state.hasChat, state.conversationID == nil else { return }
        state.conversationID = id
        followPatches(id)
    }

    /// The chat on the screen changed. The agent's changes in it go into the setup.
    public func chatChanged(_ chat: ChatModel.State) { patches?.follow(chat) }

    /// The setup for the agent, just before a message starts a turn. It has each saved change of the last turn.
    public func agentFields(_ chat: ChatModel.State) async throws -> [String: ChatJSON]? {
        guard let id = chat.conversationID else { return firstFields() }
        chatBegan(id)
        do {
            guard let patches, patches.conversationID == id else { throw RunSetupFailure.unreachable }
            return try await patches.agentFields(chat)
        } catch {
            throw ChatFailure(RunSetupFailure(error))
        }
    }

    public func saveAgain() { patches?.retry() }

    public func dismissPatchNotes() { patches?.dismissNotes() }

    public func openReview() {
        guard state.step == .goal, state.canOpenReview, let id = state.conversationID else { return }
        patches?.close()
        state.place = .review
        showReview(id)
    }

    /// Back to the chat, for the parts that the review cannot change.
    public func askForChange() {
        guard state.step == .review || state.step == .start, review?.state.pendingStart == nil else { return }
        review?.close()
        state.place = .goal
        patches?.open()
    }

    public func goToStart() {
        guard state.step == .review, review?.state.canStart == true else { return }
        state.place = .start
    }

    /// A start on its way or with an open result stays on the screen that can finish it.
    public var canGoBack: Bool {
        switch state.step {
        case .connect, .repository: false
        case .goal, .review: true
        case .start: review?.state.pendingStart == nil && state.startedRunID == nil
        }
    }

    public func back() {
        guard canGoBack else { return }
        switch state.step {
        case .goal: state.place = .repository
        case .review: askForChange()
        case .start: state.place = .review
        case .connect, .repository: break
        }
    }

    // MARK: App state

    public func enterForeground() async {
        if state.step == .review || state.step == .start { review?.open() }
        if state.step == .goal { patches?.open() }
        // The person can connect GitHub in the browser while the app is in the background.
        if state.step == .connect { await begin() }
    }

    public func enterBackground() {
        review?.close()
        patches?.close()
    }

    // MARK: Parts

    private func connected() {
        guard state.needsGitHub else { return }
        state.needsGitHub = false
        if state.place == .review || state.place == .start, let id = state.conversationID { showReview(id) }
    }

    private func lostGitHub() {
        guard !state.needsGitHub else { return }
        state.needsGitHub = true
        gitHub.connectionLost()
        review?.close()
    }

    private func showReview(_ id: String) {
        prepareReview(id)
        review?.open()
    }

    private func prepareReview(_ id: String) {
        if review?.conversationID != id {
            let review = makeReview(id)
            review.onNeedsGitHub = { [weak self] in self?.lostGitHub() }
            review.onReviewAgain = { [weak self] in
                if self?.state.place == .start { self?.state.place = .review }
            }
            review.onStarted = { [weak self] in self?.state.startedRunID = $0 }
            self.review = review
            if review.state.pendingStart != nil { state.place = .start }
        }
    }

    /// The setup of a chat that the server does not have yet.
    private func firstFields() -> [String: ChatJSON] {
        RunSetupSession(newFor: "", pick: pick).agentFields
    }

    private func followPatches(_ id: String) {
        let patches = makePatches(id, pick)
        patches.onChange = { [weak self] in self?.state.patches = $0 }
        self.patches = patches
        state.patches = patches.state
        if state.place == .goal { patches.open() }
    }

    private func dropChat() {
        chatNumber += 1
        patches?.close()
        patches?.onChange = nil
        patches = nil
        state.patches = RunSetupPatches.State()
        review?.close()
        review = nil
        state.conversationID = nil
        if state.hasChat { chat.leave() }
        state.hasChat = false
    }
}
