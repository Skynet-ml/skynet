import Foundation
import Observation
import SkynetCore

/// The result of the last action that the person must know.
enum ComputerChatNotice: Equatable {
    /// The person did not confirm with Face ID, so nothing was sent.
    case notConfirmed
    case noPasscode
    /// The chat changed during the question for Face ID, so nothing was sent.
    case chatChanged
    /// A request changed, ended, or got an answer from an unknown device.
    case requestClosed
    case answered(device: String)
    /// The agent read the message before it was taken back.
    case alreadyRead
    case failed(RelayFailure)
}

/// One chat on a computer: its content, its draft and what the person can do now.
@MainActor
@Observable
final class ComputerChatModel<Transcript: Sendable> {
    enum Delivery {
        case send, steer, queue
    }

    let computer: PairedComputer
    let chatID: String
    let panels: ComputerPanels

    /// Nothing before the first snapshot. It stays when the computer goes offline.
    private(set) var transcript: Transcript?
    private(set) var status: ComputerChatStatus?
    private(set) var connection = RelayState.connecting
    /// Why the chat has no more updates.
    private(set) var contentFailure: RelayFailure?
    var notice: ComputerChatNotice?
    /// The answer to an action got lost, so the computer may have done the work. It stays with
    /// the new snapshot, until the person closes it or starts another action.
    var isResultUnknown = false
    var draft = ""

    /// A text, an approve or an answer is on its way.
    private(set) var isWorking = false
    private(set) var isStopping = false
    /// The requests with an answer of this phone.
    private(set) var answeredHere: Set<String> {
        get { panels.context.answeredHere }
        set { panels.context.answeredHere = newValue }
    }

    @ObservationIgnored private let link: any ComputerChatLink<Transcript>
    @ObservationIgnored private let unlock: ComputerUnlock
    @ObservationIgnored private var tasks: [Task<Void, Never>] = []
    @ObservationIgnored private var isClosed = false
    /// After a lost answer, the number of the load that shows what the computer did.
    private var awaitedLoad = 0
    /// The reloads that have no number yet.
    private var reloads = 0
    private var load = 0
    /// A message with a lost answer to "take back".
    @ObservationIgnored private var maybeTakenBack: ComputerChatQueuedMessage?

    init(
        computer: PairedComputer, chatID: String, title: String, link: any ComputerChatLink<Transcript>,
        unlock: ComputerUnlock, hasConsent: Bool,
        makePanel: @escaping ComputerPanels.Make = ComputerPanels.entry
    ) {
        self.computer = computer
        self.chatID = chatID
        self.link = link
        self.unlock = unlock
        let context = ComputerPanelContext(
            computer: computer, chatID: chatID, title: title, relay: link.relay, unlock: unlock,
            hasConsent: hasConsent)
        panels = ComputerPanels(context: context, make: makePanel)
    }

    // MARK: State

    var title: String { panels.context.title }

    /// The app sets it when the person gives or takes back the AI consent.
    var hasConsent: Bool {
        get { panels.context.hasConsent }
        set { panels.update(hasConsent: newValue) }
    }

    /// Why the person cannot write, approve or answer now.
    var obstacle: ComputerChatObstacle? { obstacle(startsWork: true) }

    /// True when the person can stop, deny and take back.
    var canStop: Bool { obstacle(startsWork: false) == nil }

    var isRunning: Bool { status?.turnID != nil }

    /// The text to show about the connection. The loaded content stays below it.
    var connectionFailure: RelayFailure? {
        switch connection {
        case .waiting(let failure), .stopped(let failure): failure
        case .connecting, .connected: contentFailure
        }
    }

    /// The text for `connectionFailure`. The relay client connects again after an event that is not
    /// valid, but a chat that the phone cannot read waits for the person.
    var connectionTextKey: String? {
        guard let failure = connectionFailure else { return nil }
        let isContent = connection == .connected || connection == .connecting
        return isContent && failure == .badEvent ? "mobile.computer_chat.cannot_read" : failure.textKey
    }

    /// The files of the draft are not all on the computer.
    var waitsForFiles: Bool { panels.context.draftFiles?.isReady == false }

    var canSendDraft: Bool {
        obstacle == nil && !isWorking && !waitsForFiles
            && !(text.isEmpty && (panels.context.draftFiles?.mediaIDs ?? []).isEmpty)
    }

    private var text: String { draft.trimmingCharacters(in: .whitespacesAndNewlines) }

    private func obstacle(startsWork: Bool) -> ComputerChatObstacle? {
        ComputerChatAccess(
            isConnected: connection == .connected, mode: isCurrent && contentFailure == nil ? status?.mode : nil,
            limit: panels.context.policy?.highestMode, hasConsent: hasConsent
        ).obstacle(startsWork: startsWork)
    }

    /// The content is newer than each lost answer.
    private var isCurrent: Bool { reloads == 0 && load >= awaitedLoad }

    // MARK: Connection

    /// Follows the chat. A second call does nothing.
    func open() {
        guard tasks.isEmpty, !isClosed else { return }
        contentFailure = nil
        tasks = [
            Task { [weak self, link] in
                for await state in await link.states() {
                    guard !Task.isCancelled else { return }
                    self?.update(state)
                }
                // The computer was closed, for example by a removal or a sign-out.
                guard !Task.isCancelled else { return }
                self?.close()
            },
            Task { [weak self, link] in
                for await policy in await link.policies() {
                    guard !Task.isCancelled else { return }
                    self?.update(policy)
                }
            },
            Task { [weak self, link] in
                do {
                    for try await content in await link.contents() {
                        guard !Task.isCancelled else { return }
                        self?.update(content)
                    }
                } catch {
                    guard !Task.isCancelled else { return }
                    self?.fail(error as? RelayFailure ?? .unreachable)
                }
            },
        ]
    }

    /// Ends the use of this model and forgets the content. Nothing goes out after it. The
    /// connection belongs to the computer and stays open.
    func close() {
        isClosed = true
        connection = .connecting
        draft = ""
        stopTasks()
        forget()
    }

    private func stopTasks() {
        for task in tasks { task.cancel() }
        tasks = []
    }

    /// Tries again at once. The app also calls it when it comes back to the screen.
    func retry() async {
        guard !isClosed else { return }
        if contentFailure != nil {
            stopTasks()
            open()
        }
        await link.start()
    }

    private func update(_ state: RelayState) {
        connection = state
        panels.update(connection: state)
        // This phone must not show the content any more.
        if state == .stopped(.removed) { forget() }
    }

    // The state, the limits and the content come from three streams, so the others can arrive after
    // the removal.
    private var isRemoved: Bool { connection == .stopped(.removed) }

    private func update(_ policy: ComputerPolicy) {
        if !isRemoved { panels.update(policy: policy) }
    }

    private func fail(_ failure: RelayFailure) {
        contentFailure = failure
        // The computer took the chat out, so the phone does not show it from memory.
        if case .refused = failure { forget() }
    }

    private func forget() {
        transcript = nil
        status = nil
        notice = nil
        isResultUnknown = false
        maybeTakenBack = nil
        answeredHere = []
        panels.update(status: nil)
        panels.update(policy: nil)
    }

    private func update(_ content: ComputerChatContent<Transcript>) {
        guard !isRemoved else { return }
        let old = status
        load = content.load
        transcript = content.transcript
        status = content.status
        panels.update(status: content.status)
        if let old { explainRequests(old, content.status) }
        checkTakenBack()
    }

    /// After a lost answer to "take back", the text can be in no other place on this phone.
    private func checkTakenBack() {
        guard isCurrent, let status, let message = maybeTakenBack else { return }
        maybeTakenBack = nil
        if !status.queue.contains(where: { $0.id == message.id }) { returnToDraft(message.text) }
    }

    /// Says why a request changed or went away without an answer of this phone.
    private func explainRequests(_ old: ComputerChatStatus, _ new: ComputerChatStatus) {
        let waiting = Set(new.waitingIDs)
        for id in old.waitingIDs where !waiting.contains(id) {
            if answeredHere.remove(id) != nil { continue }
            if let device = new.answeredBy[id] {
                notice = .answered(device: device)
            } else if !isStopping, !isResultUnknown {
                notice = .requestClosed
            }
        }
        if old.approvals.contains(where: { before in
            new.approvals.contains { $0.id == before.id && $0 != before }
        }) {
            notice = .requestClosed
        }
    }

    // MARK: Actions

    /// Sends the draft. It stays until the computer has it.
    func sendDraft(_ delivery: Delivery) async {
        guard canSendDraft else { return }
        let written = draft
        let files = panels.context.draftFiles
        let sent = files?.mediaIDs ?? []
        let text = ComputerChatText(text, mediaIDs: sent)
        let action: ComputerChatAction =
            switch delivery {
            case .send: .send(text)
            case .steer: .steer(text)
            case .queue: .queue(text)
            }
        // The person can take a file out while Face ID asks. It must not go then.
        let failure = await work(action, isValid: { Set(sent).isSubset(of: files?.mediaIDs ?? []) })
        guard failure == nil else { return }
        if draft == written { draft = "" }
        files?.remove(mediaIDs: sent)
    }

    func compact() async {
        _ = await work(.compact)
    }

    /// Puts a queued message back into the draft.
    func takeBack(_ message: ComputerChatQueuedMessage) async {
        switch await work(.takeBack(messageID: message.id), ifLost: { self.maybeTakenBack = message }) {
        case nil where !isClosed: returnToDraft(message.text)
        case .refused(let code) where !isClosed && !Self.isPolicy(code): notice = .alreadyRead
        default: break
        }
    }

    /// The name of the folder of a request. The computer sends only an id with the request.
    func folderName(_ approval: ComputerChatApproval) -> String {
        panels.context.policy?.folders.first { $0.id == approval.folder }?.name ?? approval.folder
    }

    /// Approves the request one time. The value is the one that the card shows.
    func approve(_ approval: ComputerChatApproval) async {
        guard approval.shownCommand != nil else { return }
        await answer(approval.id, with: .approve(approval)) { $0.approvals.contains(approval) }
    }

    func deny(_ approval: ComputerChatApproval) async {
        guard canStop, answeredHere.insert(approval.id).inserted else { return }
        notice = nil
        isResultUnknown = false
        settle(approval.id, after: await send(.deny(approval)))
    }

    func answer(_ question: ComputerChatQuestion, _ answers: [String: [String]]) async {
        await answer(question.id, with: .answer(question, answers)) { $0.questions.contains(question) }
    }

    func stop() async {
        guard canStop, !isStopping, let status, let turnID = status.turnID else { return }
        notice = nil
        isResultUnknown = false
        isStopping = true
        // The next turn can wait for an answer before the computer says that this one stopped.
        let stopped = status.waitingIDs
        if await send(.stop(turnID: turnID)) == nil {
            answeredHere.formUnion(Set(stopped).intersection(self.status?.waitingIDs ?? []))
        }
        isStopping = false
    }

    private func answer(
        _ id: String, with action: ComputerChatAction, isWaiting: (ComputerChatStatus) -> Bool
    ) async {
        guard !isWorking, !answeredHere.contains(id) else { return }
        guard status.map(isWaiting) == true else {
            notice = .requestClosed
            return
        }
        // The event of the computer can arrive before its answer.
        let failure = await work(
            action, isValid: { self.status.map(isWaiting) == true }, beforeSend: { self.answeredHere.insert(id) })
        settle(id, after: failure)
    }

    /// Ends the answer to a request.
    private func settle(_ id: String, after failure: RelayFailure?) {
        guard let failure, !isClosed else { return }
        answeredHere.remove(id)
        if case .refused(let code) = failure, !Self.isPolicy(code) {
            // Another device was first, the time is over, or the request changed.
            notice = status?.answeredBy[id].map { .answered(device: $0) } ?? .requestClosed
            Task { await self.reload() }
        }
    }

    /// The codes of the protocol for a command that the computer does not permit or does not have.
    private static func isPolicy(_ code: String) -> Bool { code == "not_allowed" || code == "not_supported" }

    private func returnToDraft(_ text: String) {
        draft = draft.isEmpty ? text : draft + "\n" + text
    }

    /// Asks the person if the action needs it, then sends one time. When nothing was sent, it
    /// returns `.unreachable`.
    private func work(
        _ action: ComputerChatAction, isValid: () -> Bool = { true }, beforeSend: () -> Void = {},
        ifLost: () -> Void = {}
    ) async -> RelayFailure? {
        guard !isWorking, obstacle(startsWork: action.startsWork) == nil, let mode = status?.mode else {
            return .unreachable
        }
        isWorking = true
        defer { isWorking = false }
        notice = nil
        isResultUnknown = false
        let confirmation = action.confirmation(in: mode)
        do {
            switch confirmation {
            case .none: break
            case .openKey: try await unlock.unlock(computer.id)
            case .askAgain: try await unlock.askAgain(computer.id)
            }
        } catch {
            guard !isClosed else { return .unreachable }
            notice = error as? UnlockFailure == .noPasscode ? .noPasscode : .notConfirmed
            return .unreachable
        }
        // The chat can change while the person looks at the question.
        guard obstacle(startsWork: action.startsWork) == nil, isValid(), let mode = status?.mode,
            confirmation == .askAgain || action.confirmation(in: mode) == confirmation
        else {
            if !isClosed { notice = .chatChanged }
            return .unreachable
        }
        beforeSend()
        return await send(action, ifLost: ifLost)
    }

    private func send(_ action: ComputerChatAction, ifLost: () -> Void = {}) async -> RelayFailure? {
        do {
            try await link.send(action)
            return nil
        } catch {
            let failure = error as? RelayFailure ?? .unreachable
            guard !isClosed else { return failure }
            switch failure {
            case .answerLost:
                isResultUnknown = true
                ifLost()
                await reload()
            case .noConsent:
                hasConsent = false
            default:
                notice = .failed(failure)
            }
            return failure
        }
    }

    /// Loads a new snapshot. No work starts until it is here.
    private func reload() async {
        reloads += 1
        let number = await link.reload()
        reloads -= 1
        awaitedLoad = max(awaitedLoad, number)
        checkTakenBack()
    }
}
