import Foundation

/// What the setup agent gets from the goal step.
public struct RunSetupBrief: Sendable, Equatable {
    public let pick: RunSetupPick
    public let goal: String
    public let measure: String
    /// The `client_turn_id` of the first message. A repeat with the same text uses the same id.
    public let turnID: String
}

/// The chat feature. It starts a chat about a repository and sends the first message.
public protocol RunSetupChat: Sendable {
    /// Returns the id of the chat. A repeat with the same `turnID` must return the same chat.
    /// A refusal of the server throws `RunSetupFailure(status:body:)`; any other error reads as "no answer".
    func begin(_ brief: RunSetupBrief) async throws -> String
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
        public internal(set) var isStartingChat = false
        public internal(set) var chatProblem: RunSetupProblem?
        /// The chat of this setup, once it exists. The goal step then shows the chat.
        public internal(set) var conversationID: String?
        /// The app opens this run.
        public internal(set) var startedRunID: String?

        public var canSendGoal: Bool {
            !isStartingChat && conversationID == nil && [goal, measure].allSatisfy { $0.contains { !$0.isWhitespace } }
        }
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
    private let makeReview: (String) -> RunSetupReviewModel
    private let newID: () -> String
    private var brief: RunSetupBrief?
    private var pick: RunSetupPick?
    private var chatNumber = 0

    /// - Parameter conversationID: A chat that already has a setup, such as a copy of a run or a start
    ///   with an open result. The flow then begins at the review.
    public init(
        gitHub: GitHubConnectModel, picker: RepositoryPickerModel, chat: any RunSetupChat,
        conversationID: String? = nil, newID: @escaping () -> String = { UUID().uuidString },
        makeReview: @escaping (String) -> RunSetupReviewModel
    ) {
        self.gitHub = gitHub
        self.picker = picker
        self.chat = chat
        self.newID = newID
        self.makeReview = makeReview
        if let conversationID {
            state.conversationID = conversationID
            state.place = .review
        }
        gitHub.onConnected = { [weak self] in self?.connected() }
        picker.onNeedsGitHub = { [weak self] in self?.lostGitHub() }
    }

    public func begin() async {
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
        let isRepeat = brief?.pick == pick && brief?.goal == state.goal && brief?.measure == state.measure
        let brief =
            isRepeat ? self.brief! : RunSetupBrief(pick: pick, goal: state.goal, measure: state.measure, turnID: newID())
        self.brief = brief
        chatNumber += 1
        let number = chatNumber
        state.isStartingChat = true
        state.chatProblem = nil
        do {
            let id = try await chat.begin(brief)
            // The person can pick another repository during the send.
            guard number == chatNumber else { return }
            state.conversationID = id
        } catch {
            guard number == chatNumber else { return }
            let problem = RunSetupProblem(RunSetupFailure(error))
            state.chatProblem = problem
            if problem == .gitHubNeeded { lostGitHub() }
        }
        state.isStartingChat = false
    }

    public func openReview() {
        guard state.step == .goal, let id = state.conversationID else { return }
        state.place = .review
        showReview(id)
    }

    /// Back to the chat, for the parts that the review cannot change.
    public func askForChange() {
        guard state.step == .review || state.step == .start, review?.state.pendingStart == nil else { return }
        review?.close()
        state.place = .goal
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
        // The person can connect GitHub in the browser while the app is in the background.
        if state.step == .connect { await gitHub.check() }
    }

    public func enterBackground() {
        review?.close()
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
        review?.open()
    }

    private func dropChat() {
        chatNumber += 1
        review?.close()
        review = nil
        state.conversationID = nil
        state.isStartingChat = false
        state.chatProblem = nil
    }
}
