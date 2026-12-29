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
    /// The computer does not take a text of this length, so nothing was sent.
    case tooLong
    /// The computer does not have the files of the message for this phone.
    case filesMissing
    /// The model of the chat sees no images, so nothing was sent.
    case noImages
    /// Only the phone that sent the files of the message can take it back.
    case filesOfOtherPhone
    case failed(RelayFailure)
}

/// The answer to "take back".
private struct TakenBackMessage: Decodable {
    let text: String
    /// Only for the phone that sent the files.
    let mediaIDs: [String]?

    enum CodingKeys: String, CodingKey {
        case text
        case mediaIDs = "media_ids"
    }
}

/// One chat on a computer: its content, its draft and what the person can do now.
@MainActor
@Observable
final class ComputerChatModel<Transcript: Sendable> {
    enum Delivery {
        case send, steer, queue
    }

    private struct LostTakeBack {
        /// With its newest text.
        var message: ComputerChatQueuedMessage
        /// Only the link that sent the command can ask about it.
        let link: any ComputerChatLink<Transcript>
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

    /// Nothing while the chat is kept and its computer has no connection.
    @ObservationIgnored private var link: (any ComputerChatLink<Transcript>)?
    /// Counts the connections, because each one has its own load numbers.
    @ObservationIgnored private var connections = 0
    @ObservationIgnored private let unlock: ComputerUnlock
    private let texts: UnansweredCommands
    /// The last text with a lost answer. It has its own notice.
    private var lostTextID: String?
    @ObservationIgnored private var tasks: [Task<Void, Never>] = []
    /// The model has no use any more, for example after a sign-out.
    private(set) var isClosed = false
    /// Runs with each new content, so that the transcript on the screen does not compare all of it.
    @ObservationIgnored var onContent: ((Transcript, ComputerChatStatus) -> Void)?
    /// What went back into the draft and was not sent after that.
    @ObservationIgnored private var returnedTexts: [String] = []
    /// The draft and `returnedTexts` do not change while a text goes. These changes wait for the end
    /// of the send. It is nil when no text goes.
    @ObservationIgnored private var heldChanges: [() -> Void]?
    /// The old texts that ended while a text goes.
    @ObservationIgnored private var endedInSend: [(entry: UnansweredCommand, isDone: Bool)] = []
    /// What the person picked or typed for a question that waits.
    private var questionAnswers: [String: ComputerQuestionAnswers] = [:]
    /// The request with an answer that has no result yet.
    @ObservationIgnored private var requestOnItsWay: String?
    /// After a lost answer, the number of the load that shows what the computer did.
    private var awaitedLoad = 0
    @ObservationIgnored private var wasInBackground = false
    /// The reloads that have no number yet.
    private var reloads = 0
    private var load = 0
    /// The messages with a lost answer to "take back".
    @ObservationIgnored private var maybeTakenBack: [String: LostTakeBack] = [:]
    @ObservationIgnored private var takeBackTasks: [Task<Void, Never>] = []
    /// The computer can take the message out of its queue before the text is in the draft.
    @ObservationIgnored private var isTakingBack = false

    init(
        computer: SavedComputer, chatID: String, title: String, link: any ComputerChatLink<Transcript>,
        unlock: ComputerUnlock, hasConsent: Bool, unanswered: UnansweredCommands = UnansweredCommands(),
        makePanel: @escaping ComputerPanels.Make = ComputerPanels.entry
    ) {
        self.computer = computer
        self.chatID = chatID
        self.link = link
        self.unlock = unlock
        texts = unanswered
        let context = ComputerPanelContext(
            computer: computer, chatID: chatID, title: title, relay: link.relay, unlock: unlock,
            hasConsent: hasConsent)
        panels = ComputerPanels(context: context, make: makePanel)
    }

    deinit {
        for task in tasks + takeBackTasks { task.cancel() }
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
            && unansweredDraft.map(canSendAgain) != false
    }

    /// A running turn takes no files. They can go in the queue.
    var canSteerDraft: Bool { canSendDraft && panels.context.draftFiles?.mediaIDs.isEmpty != false }

    /// The person wrote, picked or attached something that is not on the computer, or a text is on
    /// its way back from it.
    var hasUnsent: Bool {
        !text.isEmpty || !questionAnswers.isEmpty || waitsForFiles || isTakingBack || !maybeTakenBack.isEmpty
            || panels.context.draftFiles?.mediaIDs.isEmpty == false
            || heldChanges?.isEmpty == false
    }

    /// The texts of this chat with a lost answer. The computer may have done them.
    var unanswered: [UnansweredCommand] { texts.waiting(for: computer, chatID: chatID) }

    /// The draft is a text that the computer may have. A text that came back is not: it goes with a new id.
    private var unansweredDraft: UnansweredCommand? { unanswered.last(where: isDraft) }

    private func isDraft(_ entry: UnansweredCommand) -> Bool {
        entry.text == text && hasSameFiles(entry) && draftRest(without: entry) != nil
    }

    private func hasSameFiles(_ entry: UnansweredCommand) -> Bool {
        entry.mediaIDs == panels.context.draftFiles?.mediaIDs ?? []
    }

    func canSendAgain(_ entry: UnansweredCommand) -> Bool {
        obstacle == nil && !isWorking && hasFiles(entry)
            && unanswered.contains { $0.id == entry.id && $0.resends < UnansweredCommands.maxResends }
    }

    /// The computer deletes a file that it does not need, so a text goes again only with its files in the draft.
    private func hasFiles(_ entry: UnansweredCommand) -> Bool {
        Set(entry.mediaIDs).isSubset(of: panels.context.draftFiles?.mediaIDs ?? [])
    }

    /// The draft can have more files than the text. Then only the computer can tell.
    private func hasUnseenImage(_ entry: UnansweredCommand) async -> Bool {
        guard hasSameFiles(entry) else { return false }
        return await panels.context.draftFiles?.hasUnseenImage() == true
    }

    /// The notice of a text says it already.
    var showsResultUnknown: Bool { isResultUnknown && !unanswered.contains { $0.id == lostTextID } }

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
        guard tasks.isEmpty, !isClosed, let link else { return }
        contentFailure = nil
        texts.open(computer)
        tasks = [
            Task { [weak self] in
                for await state in await link.states() {
                    guard !Task.isCancelled else { return }
                    self?.update(state)
                }
                // The computer was closed, for example by a removal or a sign-out.
                guard !Task.isCancelled else { return }
                self?.close()
            },
            Task { [weak self] in
                for await policy in await link.policies() {
                    guard !Task.isCancelled else { return }
                    self?.update(policy)
                }
            },
            Task { [weak self] in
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
        stopTasks()
        endTakeBacks()
        forget()
        draft = ""
    }

    /// Stops the updates and keeps the content. `open` starts them again.
    func pause() { stopTasks() }

    /// The connection of the computer ends, but the chat is kept. Nothing goes out before `move`.
    func disconnect() {
        pause()
        stopTakeBackTasks()
        link = nil
        contentFailure = nil
        update(.connecting)
        // The numbers start again with the next connection.
        load = 0
        awaitedLoad = 1
    }

    /// Goes on over a new connection, after `disconnect`.
    func move(to link: any ComputerChatLink<Transcript>) {
        guard !isClosed, self.link == nil else { return }
        self.link = link
        connections += 1
        panels.move(to: link.relay)
        for id in maybeTakenBack.keys { followTakeBack(id) }
    }

    private func stopTasks() {
        for task in tasks { task.cancel() }
        tasks = []
    }

    func enteredBackground() { wasInBackground = true }

    /// The app is active again. The end of a question for Face ID or the passcode changes nothing.
    func returnedToFront() async {
        guard wasInBackground else { return }
        wasInBackground = false
        await retry()
    }

    /// Tries again at once.
    func retry() async {
        guard !isClosed else { return }
        if contentFailure != nil {
            stopTasks()
            open()
        }
        await link?.start()
    }

    private func update(_ state: RelayState) {
        connection = state
        panels.update(connection: state)
        // This phone must not show the content any more.
        if state == .stopped(.removed) {
            texts.delete(computer.id)
            endTakeBacks()
            forget()
        }
        guard state == .connected else { return }
        for entry in unanswered { tasks.append(Task { [weak self] in await self?.settle(entry) }) }
    }

    /// Asks the computer what became of a text. Nothing goes again here.
    private func settle(_ entry: UnansweredCommand) async {
        var failure: RelayFailure?
        do {
            guard let link, try await link.isDone(entry.command) else { return }
        } catch {
            guard let refusal = error as? RelayFailure else { return }
            failure = refusal
        }
        guard !Task.isCancelled, !isClosed, unanswered.contains(where: { $0.id == entry.id }) else { return }
        // A send that has the text takes it out of the draft before the change.
        let wasThere = isInDraft(entry)
        if heldChanges != nil { endedInSend.append((entry, failure == nil)) }
        changeDraft { self.end(entry, failure, wasThere: wasThere) }
    }

    private func end(_ entry: UnansweredCommand, _ failure: RelayFailure?, wasThere: Bool) {
        guard unanswered.contains(where: { $0.id == entry.id }) else { return }
        if entry.id == lostTextID { isResultUnknown = false }
        if let failure {
            notice = .failed(failure)
            if !wasThere, !isInDraft(entry) { returnToDraft(entry.text) }
        } else if hasSameFiles(entry), let rest = draftRest(without: entry) {
            draft = rest
            panels.context.draftFiles?.remove(mediaIDs: entry.mediaIDs)
        }
        texts.remove(entry.id)
    }

    /// Looks for whole lines, not for a part of a word.
    private func isInDraft(_ entry: UnansweredCommand) -> Bool {
        entry.text.isEmpty || "\n\(text)\n".contains("\n\(entry.text)\n") || draftRest(without: entry) != nil
    }

    /// The computer did a text that is still in the draft.
    private var hasDoneText: Bool {
        endedInSend.contains { $0.isDone && hasSameFiles($0.entry) && draftRest(without: $0.entry) != nil }
    }

    private func changeDraft(_ change: @escaping () -> Void) {
        if heldChanges == nil { change() } else { heldChanges?.append(change) }
    }

    /// Runs `send`, and then the changes of the draft that came during it.
    private func holdDraft(during send: () async -> Void) async {
        heldChanges = []
        await send()
        let changes = heldChanges ?? []
        heldChanges = nil
        endedInSend = []
        guard !isClosed else { return }
        for change in changes { change() }
    }

    /// The draft when the text of `entry` goes out of it: nothing, or the texts that came back after
    /// it. It is nil when the draft does not have the text, or has it only because it came back.
    private func draftRest(without entry: UnansweredCommand) -> String? {
        var written = text
        var rest: [String] = []
        for returned in returnedTexts.reversed() {
            let end = returned.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !end.isEmpty, "\n\(written)".hasSuffix("\n\(end)") else { continue }
            written = written.dropLast(end.count).trimmingCharacters(in: .whitespacesAndNewlines)
            rest.insert(returned, at: 0)
        }
        if written == entry.text { return rest.joined(separator: "\n") }
        return text == entry.text && !written.isEmpty ? "" : nil
    }

    /// The person gives up the text.
    func dismiss(_ entry: UnansweredCommand) {
        // The end goes first, because it can change the draft.
        guard !endedInSend.contains(where: { $0.entry.id == entry.id }) else { return }
        if entry.id == lostTextID { isResultUnknown = false }
        texts.remove(entry.id)
    }

    /// Sends the same command with the same id, after the computer says that it does not know it.
    func sendAgain(_ entry: UnansweredCommand) async {
        guard canSendAgain(entry) else { return }
        var failure: RelayFailure?
        await holdDraft {
            let isWritten = hasSameFiles(entry) && draftRest(without: entry) != nil
            isWorking = true
            await settle(entry)
            isWorking = false
            @MainActor func isWaiting() -> Bool {
                unanswered.contains { $0.id == entry.id } && !endedInSend.contains { $0.entry.id == entry.id }
            }
            guard isWaiting() else { return }
            failure = await work(
                entry.action, again: entry,
                refusal: { await hasUnseenImage(entry) ? .noImages : nil },
                isValid: { isWaiting() && hasFiles(entry) && !(isWritten && hasDoneText) })
            guard failure == nil else { return }
            if isWritten, let rest = draftRest(without: entry) { draft = rest }
            panels.context.draftFiles?.remove(mediaIDs: entry.mediaIDs)
        }
        // Only the state of the command says if the refusal is about the first try.
        guard case .refused(_, let reason) = failure else { return }
        await settle(entry)
        guard !isClosed else { return }
        if reason == "unknown_file" {
            panels.context.draftFiles?.removeMissing(mediaIDs: entry.mediaIDs)
            notice = .filesMissing
        }
        if reason == "no_images" { notice = .noImages }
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

    /// The texts that the person typed and did not send stay in the draft.
    private func forget() {
        transcript = nil
        status = nil
        notice = nil
        isResultUnknown = false
        answeredHere = []
        for id in questionAnswers.keys.sorted() { keepTypedAnswer(id) }
        panels.update(status: nil)
        panels.update(policy: nil)
    }

    private func endTakeBacks() {
        maybeTakenBack = [:]
        stopTakeBackTasks()
    }

    private func stopTakeBackTasks() {
        for task in takeBackTasks { task.cancel() }
        takeBackTasks = []
    }

    private func update(_ content: ComputerChatContent<Transcript>) {
        guard !isRemoved else { return }
        let old = status
        load = content.load
        transcript = content.transcript
        status = content.status
        panels.update(status: content.status)
        onContent?(content.transcript, content.status)
        for message in content.status.queue where maybeTakenBack[message.id] != nil {
            maybeTakenBack[message.id]?.message = message
        }
        if let old { explainRequests(old, content.status) }
    }

    /// After a lost answer to "take back", the text can be in no other place on this phone. A message
    /// also leaves the queue when the agent reads it, so only the computer can say what happened.
    /// While the computer has no connection, the question waits for the next one.
    private func followTakeBack(_ id: String) {
        guard let link, let lost = maybeTakenBack[id]?.link else { return }
        takeBackTasks.append(Task { [weak self] in
            var failure: RelayFailure?
            do {
                try await lost.waitForLostTakeBack(.takeBack(messageID: id), over: link.relay)
            } catch {
                failure = error as? RelayFailure ?? .unreachable
            }
            guard !Task.isCancelled else { return }
            self?.endTakeBack(id, failure)
        })
    }

    private func endTakeBack(_ id: String, _ failure: RelayFailure?) {
        guard let message = maybeTakenBack.removeValue(forKey: id)?.message else { return }
        switch failure {
        case nil: break
        // The computer stopped during the work and will never know. A text that is two times on the
        // screen is better than a lost one.
        case .answerLost where queued(id) == nil: break
        case .refused(_, "already_started"):
            notice = .alreadyRead
            return
        case .refused(_, "other_phone"):
            notice = .filesOfOtherPhone
            return
        default: return
        }
        // Only the lost answer had the ids of the files.
        returnToDraft(message.text, names: message.mediaNames, mediaIDs: [])
    }

    /// Says why a request changed or went away without an answer of this phone.
    private func explainRequests(_ old: ComputerChatStatus, _ new: ComputerChatStatus) {
        let waiting = Set(new.waitingIDs)
        for id in old.waitingIDs where !waiting.contains(id) {
            keepTypedAnswer(id)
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

    func answers(to question: ComputerChatQuestion) -> ComputerQuestionAnswers {
        questionAnswers[question.id] ?? ComputerQuestionAnswers()
    }

    func setAnswers(_ answers: ComputerQuestionAnswers, to question: ComputerChatQuestion) {
        questionAnswers[question.id] = answers
    }

    /// The question went away. The person does not lose what they typed and did not send.
    private func keepTypedAnswer(_ id: String) {
        // Only the result says if the computer has the text.
        guard id != requestOnItsWay else { return }
        guard let text = questionAnswers.removeValue(forKey: id)?.typedText, !text.isEmpty else { return }
        returnToDraft(text)
    }

    // MARK: Actions

    /// Sends the draft. It stays until the computer has it.
    func sendDraft(_ delivery: Delivery) async {
        guard canSendDraft else { return }
        // With a new id, the same text could run two times.
        if let entry = unansweredDraft { return await sendAgain(entry) }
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
        await holdDraft {
            // During Face ID, the person can take a file out, and an old text of the draft can end.
            // The copy must not go then.
            let failure = await work(
                action, refusal: { await files?.hasUnseenImage() == true ? .noImages : nil },
                isValid: { Set(sent).isSubset(of: files?.mediaIDs ?? []) && !hasDoneText })
            if case .refused(_, "unknown_file") = failure, !isClosed {
                // The computer deletes a file that no message used for a day. The text stays.
                files?.removeMissing(mediaIDs: sent)
                notice = .filesMissing
            }
            // The model can change after the phone asked.
            if case .refused(_, "no_images") = failure, !isClosed { notice = .noImages }
            // Now the computer can have these texts.
            if failure == nil || failure == .answerLost { returnedTexts = [] }
            guard failure == nil else { return }
            if draft == written { draft = "" }
            files?.remove(mediaIDs: sent)
        }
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
        guard canTakeBack(message), !isTakingBack else { return }
        isTakingBack = true
        defer { isTakingBack = false }
        // Another phone can edit the message during Face ID, and its removal can arrive before the answer.
        var known = message
        var answer: Data?
        let failure = await work(
            .takeBack(messageID: message.id), isValid: { canTakeBack(queued(message.id) ?? message) },
            beforeSend: { known = queued(message.id) ?? message }, ifDone: { answer = $0 },
            ifLost: { link in
                maybeTakenBack[message.id] = LostTakeBack(message: queued(message.id) ?? known, link: link)
                followTakeBack(message.id)
            })
        switch failure {
        case nil where !isClosed:
            let taken = answer.flatMap { try? JSONDecoder().decode(TakenBackMessage.self, from: $0) }
            returnToDraft(taken?.text ?? known.text, names: known.mediaNames, mediaIDs: taken?.mediaIDs ?? [])
        case .refused(_, "already_started") where !isClosed: notice = .alreadyRead
        case .refused(_, "other_phone") where !isClosed: notice = .filesOfOtherPhone
        default: break
        }
    }

    private func queued(_ id: String) -> ComputerChatQueuedMessage? { status?.queue.first { $0.id == id } }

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
            action, isValid: { self.status.map(isWaiting) == true },
            beforeSend: {
                self.answeredHere.insert(id)
                self.requestOnItsWay = id
            })
        requestOnItsWay = nil
        if failure == nil { removeSentText(action, from: id) }
        settle(id, after: failure)
    }

    /// The computer has these texts. What the person typed later, or typed and then skipped, stays.
    private func removeSentText(_ action: ComputerChatAction, from id: String) {
        guard let typed = questionAnswers[id]?.typed else { return }
        var sent: [String: [String]] = [:]
        if case .answer(_, let values) = action { sent = values }
        var rest = ComputerQuestionAnswers()
        rest.typed = typed.filter { item, text in
            sent[item]?.contains(text.trimmingCharacters(in: .whitespacesAndNewlines)) != true
        }
        questionAnswers[id] = rest
    }

    /// Ends the answer to a request.
    private func settle(_ id: String, after failure: RelayFailure?) {
        guard !isClosed else {
            questionAnswers[id] = nil
            return
        }
        if failure != nil { answeredHere.remove(id) }
        if case .refused(let code, _) = failure, !Self.isPolicy(code) {
            keepTypedAnswer(id)
            // Another device was first, the time is over, or the request changed.
            notice = status?.answeredBy[id].map { .answered(device: $0) } ?? .requestClosed
            Task { await self.reload() }
        } else if status?.waitingIDs.contains(id) != true {
            // The question went away before the result, so no later content returns the text.
            keepTypedAnswer(id)
        }
    }

    /// The codes of the protocol for a command that the computer does not permit, does not have, or
    /// runs only through our server. The request on the computer did not change.
    private static func isPolicy(_ code: String) -> Bool {
        ["not_allowed", "not_supported", RoutedRelay.serverNeededCode].contains(code)
    }

    private func returnToDraft(_ text: String, names: [String], mediaIDs: [String]) {
        returnToDraft(text)
        guard !names.isEmpty else { return }
        changeDraft {
            if let files = self.panels.context.draftFiles, mediaIDs.count == names.count {
                files.add(mediaIDs: mediaIDs, names: names)
            } else {
                self.notice = .filesMissing
            }
        }
    }

    private func returnToDraft(_ text: String) {
        changeDraft {
            self.returnedTexts.append(text)
            self.draft = self.draft.isEmpty ? text : self.draft + "\n" + text
        }
    }

    /// Asks the person if the action needs it, then sends one time. When nothing was sent, it
    /// returns `.unreachable`. `refusal` runs first, so the person does not confirm for nothing.
    private func work(
        _ action: ComputerChatAction, again: UnansweredCommand? = nil,
        refusal: () async -> ComputerChatNotice? = { nil }, isValid: () -> Bool = { true },
        beforeSend: () -> Void = {}, ifDone: (Data?) -> Void = { _ in },
        ifLost: (any ComputerChatLink<Transcript>) -> Void = { _ in }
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
        guard !isClosed else { return .unreachable }
        let obstacle = obstacle(startsWork: action.startsWork)
        let isSame = isValid()
            && status.map { confirmation == .askAgain || action.confirmation(in: $0.mode) == confirmation } == true
        guard obstacle == nil, isSame else {
            // The chat is the same when only the connection changed.
            let isOffline = obstacle == .notConnected || obstacle == .loading
            notice = isSame && isOffline ? .failed(contentFailure ?? .unreachable) : .chatChanged
            return .unreachable
        }
        beforeSend()
        return await send(action, again: again, ifDone: ifDone, ifLost: ifLost)
    }

    /// Sends a text, and keeps it until the answer.
    private func send(
        _ message: ComputerChatText, _ action: ComputerChatAction, again: UnansweredCommand?,
        over link: any ComputerChatLink<Transcript>
    ) async throws -> Data? {
        let command = try again?.command ?? link.command(for: action)
        texts.begin(command, message, for: computer, chatID: chatID)
        do {
            let answer = try await link.send(command)
            texts.remove(command.id)
            return answer
        } catch {
            let isLost = error as? RelayFailure == .answerLost
            // The result of a stop or a refusal can get lost while the text is on its way.
            if isLost, !isResultUnknown { lostTextID = command.id }
            // A failure of the second try says nothing about the first one. After the person left the
            // chat, no draft has the text.
            if isLost || again != nil || isClosed { texts.end(command.id) } else { texts.remove(command.id) }
            throw error
        }
    }

    private func send(
        _ action: ComputerChatAction, again: UnansweredCommand? = nil, ifDone: (Data?) -> Void = { _ in },
        ifLost: (any ComputerChatLink<Transcript>) -> Void = { _ in }
    ) async -> RelayFailure? {
        guard let link else { return .unreachable }
        do {
            if let message = action.message {
                ifDone(try await send(message, action, again: again, over: link))
            } else {
                ifDone(try await link.send(action))
            }
            return nil
        } catch RemoteControlError.tooLarge {
            if !isClosed { notice = .tooLong }
            return .unreachable
        } catch {
            let failure = error as? RelayFailure ?? .unreachable
            guard !isClosed else { return failure }
            switch failure {
            case .answerLost:
                isResultUnknown = true
                if action.message == nil { lostTextID = nil }
                ifLost(link)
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
        while let link {
            let connection = connections
            let number = await link.reload()
            // The chat can move to a new connection before the number is here.
            guard self.link != nil, connection == connections else { continue }
            awaitedLoad = max(awaitedLoad, number)
            break
        }
        reloads -= 1
    }
}

extension ComputerChatAction {
    /// The text of the person that the phone keeps until the answer.
    fileprivate var message: ComputerChatText? {
        switch self {
        case .send(let text), .queue(let text), .steer(let text, _): text
        default: nil
        }
    }
}
