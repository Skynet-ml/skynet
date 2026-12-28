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
        /// The person sent the goal, and the question about the outside AI services has no answer yet.
        var isAsking = false
        /// The chat of this setup, once the server has it.
        public internal(set) var conversationID: String?
        /// `nil` until the chat loaded.
        public internal(set) var turn: RunSetupTurn?
        /// The app opens this run.
        public internal(set) var startedRunID: String?

        public var canSendGoal: Bool {
            !hasChat && !isAsking && [goal, measure].allSatisfy { $0.contains { !$0.isWhitespace } }
        }

        /// More changes can come while a turn runs.
        public var canOpenReview: Bool { conversationID != nil && turn?.isWorking == false }
    }

    public private(set) var state = State() {
        didSet { onChange?(state) }
    }
    public var onChange: ((State) -> Void)?
    /// The first message and the start both send work to outside AI services. The chat asks for its other messages.
    public var requireConsent: RunConsent?

    public let gitHub: GitHubConnectModel
    public let picker: RepositoryPickerModel
    /// `nil` until the first review.
    public private(set) var review: RunSetupReviewModel? {
        // The view connects itself to a new review here, before the review opens.
        didSet { onChange?(state) }
    }

    private let chat: any RunSetupChat
    private let client: RunSetupClient
    private let store: RunSetupStore
    private let makeReview: (String, RunSetupPick?) -> RunSetupReviewModel
    private var pick: RunSetupPick?
    private var chatNumber = 0

    /// - Parameters:
    ///   - conversationID: A chat that already has a setup, such as a copy of a run or a start with an open
    ///     result. The flow then begins at the review.
    ///   - opensChat: The setup is not ready, so the flow begins at the chat.
    public init(
        gitHub: GitHubConnectModel, picker: RepositoryPickerModel, chat: any RunSetupChat,
        connection: any RunSetupConnection, store: RunSetupStore, conversationID: String? = nil,
        opensChat: Bool = false, makeReview: @escaping (String, RunSetupPick?) -> RunSetupReviewModel
    ) {
        self.gitHub = gitHub
        self.picker = picker
        self.chat = chat
        client = RunSetupClient(connection: connection)
        self.store = store
        self.makeReview = makeReview
        if let conversationID {
            state.conversationID = conversationID
            state.hasChat = true
            state.place = opensChat ? .goal : .review
            let open = store.openSetup
            pick = open?.conversationID == conversationID ? open?.pick : nil
            keepOpen()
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
        // Before the chat opens: after a "Not now" the form still shows the text.
        if let requireConsent {
            state.isAsking = true
            let isAllowed = await requireConsent(false)
            state.isAsking = false
            // The person can go back and pick another repository before the question shows.
            guard isAllowed, state.step == .goal, state.canSendGoal, pick == self.pick else { return }
        }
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
        keepOpen()
    }

    /// The chat on the screen changed.
    public func chatChanged(_ chat: ChatModel.State) {
        guard chat.conversationID != nil, chat.conversationID == state.conversationID, chat.phase == .ready else {
            return
        }
        let turn = RunSetupTurn(chat)
        if turn != state.turn { state.turn = turn }
    }

    /// The setup for the agent, just before a message starts a turn. `nil` when the chat has none any more.
    public func agentFields(_ chat: ChatModel.State) async throws -> [String: ChatJSON]? {
        guard let id = chat.conversationID else { return withPick(RunSetupSession.newAgentFields) }
        chatBegan(id)
        do {
            guard state.conversationID == id, !chat.hasLostTurn else { throw RunSetupFailure.unreachable }
            if let fields = try await client.agentFields(id) { return withPick(fields) }
            // Its run started, or a person deleted it.
            store.endSetup(id)
            return nil
        } catch {
            throw ChatFailure(RunSetupFailure(error))
        }
    }

    public func openReview() {
        guard state.step == .goal, state.canOpenReview, let id = state.conversationID else { return }
        state.place = .review
        showReview(id)
    }

    /// Back to the chat, for the parts that the review cannot change.
    public func askForChange() {
        guard state.step == .review || state.step == .start, review?.state.pendingStart == nil else { return }
        review?.close()
        state.place = .goal
        keepOpen()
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
        case .start:
            review?.state.pendingStart == nil && review?.state.isAsking != true && state.startedRunID == nil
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
        // The person can connect GitHub in the browser while the app is in the background.
        if state.step == .connect { await begin() }
    }

    public func enterBackground() { review?.close() }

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
            let review = makeReview(id, pick)
            review.requireConsent = requireConsent
            review.onNeedsGitHub = { [weak self] in self?.lostGitHub() }
            review.onReviewAgain = { [weak self] in
                if self?.state.place == .start { self?.state.place = .review }
            }
            review.onStarted = { [weak self] in self?.state.startedRunID = $0 }
            self.review = review
            if review.state.pendingStart != nil { state.place = .start }
        }
    }

    /// The app can end before the run starts, and the next start of the app then opens this setup.
    private func keepOpen() {
        guard state.place == .goal, let id = state.conversationID else { return }
        store.openSetup = RunSetupOpen(conversationID: id, pick: pick)
    }

    private func withPick(_ fields: [String: ChatJSON]) -> [String: ChatJSON] {
        guard let pick, fields["repository"] == nil, fields["repo_path"] == nil else { return fields }
        return fields.merging(["repository": .string(pick.repository), "repo_branch": .string(pick.branch)]) { $1 }
    }

    private func dropChat() {
        chatNumber += 1
        state.turn = nil
        review?.close()
        review = nil
        state.conversationID = nil
        if state.hasChat { chat.leave() }
        state.hasChat = false
    }
}
