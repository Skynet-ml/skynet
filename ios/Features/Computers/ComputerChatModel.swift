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
    /// The computer does not have the files of the message for this phone.
    case filesMissing
    /// The model of the chat sees no images, so nothing was sent.
    case noImages
    /// Only the phone that sent the files of the message can take it back.
    case filesOfOtherPhone
    case failed(RelayFailure)
}

/// One chat on a computer: its content, its draft and what the person can do now.
@MainActor
@Observable
final class ComputerChatModel<Transcript: Sendable> {
    enum Delivery {
        case send, steer, queue
    }

    let computer: SavedComputer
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
    /// The model has no use any more, for example after a sign-out.
    private(set) var isClosed = false
    /// Runs with each new content, so that the transcript on the screen does not compare all of it.
    @ObservationIgnored var onContent: ((Transcript, ComputerChatStatus) -> Void)?
    /// What the person picked or typed for a question that waits.
    private var questionAnswers: [String: ComputerQuestionAnswers] = [:]
    /// After a lost answer, the number of the load that shows what the computer did.
    private var awaitedLoad = 0
    /// The reloads that have no number yet.
    private var reloads = 0
    private var load = 0
    /// A message with a lost answer to "take back".
    @ObservationIgnored private var maybeTakenBack: ComputerChatQueuedMessage?

    init(
        computer: SavedComputer, chatID: String, title: String, link: any ComputerChatLink<Transcript>,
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

    deinit {
        for task in tasks { task.cancel() }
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
        // The computer refuses files with no text.
        obstacle == nil && !isWorking && !waitsForFiles && !text.isEmpty
    }

    /// A running turn takes no files. They can go in the queue.
    var canSteerDraft: Bool { canSendDraft && panels.context.draftFiles?.mediaIDs.isEmpty != false }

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
        questionAnswers = [:]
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
        onContent?(content.transcript, content.status)
        if let old { explainRequests(old, content.status) }
        checkTakenBack()
    }

    /// After a lost answer to "take back", the text can be in no other place on this phone.
    private func checkTakenBack() {
        guard isCurrent, let status, let message = maybeTakenBack else { return }
        maybeTakenBack = nil
        // Only the lost answer had the ids of the files.
        if !status.queue.contains(where: { $0.id == message.id }) { returnToDraft(message, mediaIDs: []) }
    }

    /// Says why a request changed or went away without an answer of this phone.
    private func explainRequests(_ old: ComputerChatStatus, _ new: ComputerChatStatus) {
        let waiting = Set(new.waitingIDs)
        for id in old.waitingIDs where !waiting.contains(id) {
            if answeredHere.remove(id) != nil { continue }
            keepTypedAnswer(id)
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

    func answers(to question: ComputerChatQuestion) -> ComputerQuestionAnswers {
        questionAnswers[question.id] ?? ComputerQuestionAnswers()
    }

    func setAnswers(_ answers: ComputerQuestionAnswers, to question: ComputerChatQuestion) {
        questionAnswers[question.id] = answers
    }

    /// The question ended without the answer of this phone. The person does not lose what they typed.
    private func keepTypedAnswer(_ id: String) {
        guard let text = questionAnswers.removeValue(forKey: id)?.typedText, !text.isEmpty else { return }
        returnToDraft(text)
    }

    // MARK: Actions

    /// Sends the draft. It stays until the computer has it.
    func sendDraft(_ delivery: Delivery) async {
        guard canSendDraft else { return }
        let written = draft
        let files = panels.context.draftFiles
        let sent = files?.mediaIDs ?? []
        let text = ComputerChatText(text, mediaIDs: sent)
        let action: ComputerChatAction
        switch delivery {
        case .send: action = .send(text)
        case .queue: action = .queue(text)
        case .steer:
            // The text is for the turn on the screen, not for one that starts during Face ID.
            guard canSteerDraft, let turnID = status?.turnID else { return }
            action = .steer(text, turnID: turnID)
        }
        // The person can take a file out while Face ID asks. It must not go then.
        let failure = await work(
            action, refusal: { await files?.hasUnseenImage() == true ? .noImages : nil },
            isValid: { Set(sent).isSubset(of: files?.mediaIDs ?? []) })
        if case .refused(_, "unknown_file") = failure, !isClosed {
            // The computer deletes a file that no message used for a day. The text stays.
            files?.removeMissing(mediaIDs: sent)
            notice = .filesMissing
        }
        // The model can change after the phone asked.
        if case .refused(_, "no_images") = failure, !isClosed { notice = .noImages }
        guard failure == nil else { return }
        if draft == written { draft = "" }
        files?.remove(mediaIDs: sent)
    }

    func compact() async {
        _ = await work(.compact)
    }

    /// Starts the queue again after a stop.
    func resumeQueue() async {
        _ = await work(.resumeQueue)
    }

    /// The draft must have room for the files of the message, or a take-back would lose them.
    func canTakeBack(_ message: ComputerChatQueuedMessage) -> Bool {
        message.mediaNames.isEmpty || panels.context.draftFiles?.hasRoom(for: message.mediaNames.count) == true
    }

    /// Puts a queued message back into the draft.
    func takeBack(_ message: ComputerChatQueuedMessage) async {
        guard canTakeBack(message) else { return }
        var mediaIDs: [String] = []
        let failure = await work(
            .takeBack(messageID: message.id), ifLost: { self.maybeTakenBack = message }, onAnswer: { mediaIDs = $0 })
        switch failure {
        case nil where !isClosed: returnToDraft(message, mediaIDs: mediaIDs)
        case .refused(_, "other_phone") where !isClosed: notice = .filesOfOtherPhone
        case .refused(let code, _) where !isClosed && !Self.isPolicy(code): notice = .alreadyRead
        default: break
        }
    }

    /// The name of the folder of a request: the approved one, or the one in the request.
    func folderName(_ approval: ComputerChatApproval) -> String {
        if let folder = panels.context.policy?.folders.first(where: { $0.id == approval.folder }) { return folder.name }
        return approval.folderName.isEmpty ? approval.folder : approval.folderName
    }

    /// The folder name in the request, when the card shows another name for the folder.
    func otherFolderName(_ approval: ComputerChatApproval) -> String? {
        approval.folderName.isEmpty || approval.folderName == folderName(approval) ? nil : approval.folderName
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

    func accept(_ question: ComputerChatQuestion) async { await answer(question, question.acceptance) }

    /// Ends the question without an answer. For a confirmation, this declines it.
    func skip(_ question: ComputerChatQuestion) async {
        await answer(question.id, with: .skip(question)) { $0.questions.contains(question) }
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
        guard let failure, !isClosed else {
            questionAnswers[id] = nil
            return
        }
        answeredHere.remove(id)
        if case .refused(let code, _) = failure, !Self.isPolicy(code) {
            keepTypedAnswer(id)
            // Another device was first, the time is over, or the request changed.
            notice = status?.answeredBy[id].map { .answered(device: $0) } ?? .requestClosed
            Task { await self.reload() }
        }
    }

    /// The codes of the protocol for a command that the computer does not permit or does not have.
    private static func isPolicy(_ code: String) -> Bool { code == "not_allowed" || code == "not_supported" }

    private func returnToDraft(_ message: ComputerChatQueuedMessage, mediaIDs: [String]) {
        returnToDraft(message.text)
        guard !message.mediaNames.isEmpty else { return }
        if let files = panels.context.draftFiles, mediaIDs.count == message.mediaNames.count {
            files.add(mediaIDs: mediaIDs, names: message.mediaNames)
        } else {
            notice = .filesMissing
        }
    }

    private func returnToDraft(_ text: String) {
        draft = draft.isEmpty ? text : draft + "\n" + text
    }

    /// Asks the person if the action needs it, then sends one time. When nothing was sent, it
    /// returns `.unreachable`. `refusal` runs first, so the person does not confirm for nothing.
    private func work(
        _ action: ComputerChatAction, refusal: () async -> ComputerChatNotice? = { nil },
        isValid: () -> Bool = { true }, beforeSend: () -> Void = {}, ifLost: () -> Void = {},
        onAnswer: ([String]) -> Void = { _ in }
    ) async -> RelayFailure? {
        guard !isWorking, obstacle(startsWork: action.startsWork) == nil, let mode = status?.mode else {
            return .unreachable
        }
        isWorking = true
        defer { isWorking = false }
        notice = nil
        isResultUnknown = false
        let refused = await refusal()
        guard !isClosed, refused == nil else {
            if !isClosed { notice = refused }
            return .unreachable
        }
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
        return await send(action, ifLost: ifLost, onAnswer: onAnswer)
    }

    private func send(
        _ action: ComputerChatAction, ifLost: () -> Void = {}, onAnswer: ([String]) -> Void = { _ in }
    ) async -> RelayFailure? {
        do {
            onAnswer(try await link.send(action))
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
