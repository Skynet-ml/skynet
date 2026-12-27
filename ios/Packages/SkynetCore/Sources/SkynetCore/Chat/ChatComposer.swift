import Foundation

/// What the person writes, picks and answers in one cloud chat. It has no UI types.
///
/// It owns the chat's page and follows its turn. Nothing here starts a paid turn without a tap: a failed send
/// waits for the person, and a message that the agent did not read comes back into the draft.
@MainActor
public final class ChatComposer {
    /// What the main button does now.
    public enum Action: Sendable, Equatable {
        case send
        /// The first message of a new chat can have arrived. Look for it in the person's chats; this sends nothing.
        case check
        /// Send the text into the turn that runs.
        case steer
        case stop
        /// A send, a steer or a stop is on its way.
        case busy
        case none(Reason)
    }

    public enum Reason: Sendable, Equatable {
        case empty
        /// The chat is not loaded, or it is gone.
        case noChat
        case uploading
        /// The person must remove the file or upload it again.
        case failedFile
        /// Files can only go with a message of their own, after the turn.
        case filesDuringTurn
        case compacting
        /// The turn started on another device or before the app started, and only its starter has its key.
        case turnOfAnotherDevice
        /// The draft has a message that can be with the running turn already. The turn shows if the agent reads it.
        /// Only `sendAgain` sends it into the turn a second time.
        case notConfirmed
        case tooLong(limit: Int)
        /// The key of the picked model cannot pay, and only the person moves the chat to Skynet credit.
        case keyDeleted(String)
        case keyIsOff(String)
        case keyNotWorking(String)
    }

    /// One fact for the person. It never holds a price, a link or the server's text.
    public enum Notice: Sendable, Equatable {
        /// Nobody knows whether the message arrived. The draft is still here, and `action` says what a tap does.
        case notConfirmed
        /// The person's chats do not have the message now. It can still arrive, and a second send can then start a
        /// second paid turn. Only `sendAgain` sends it.
        case notFound
        /// The message did not leave the phone. The draft is still here.
        case notSent(ChatFailure)
        case emptyBalance
        /// The chat has newer messages, which are on the screen now. Read them and send again.
        case newerMessages
        case refused(ChatFailure)
        /// The server could not use the key of the picked model. The draft and the pick are still here.
        case keyRefused(String)
        /// The server does not run the picked model on its key in this chat.
        case modelNotOnKey(String)
        /// The message can have arrived, so a repeat keeps its payer: this key, or Skynet credit for nil. The pick
        /// shows it now, and nothing was sent.
        case keepsModel(String?)
        /// The lost message is not in the chats, and the key of the pick cannot pay for a repeat.
        case blocked(Reason)
        /// A turn on a key ended with an error.
        case keyTurnFailed(String)
        /// The message of a new chat arrived already, but the server did not name the chat. It is in the list.
        case sentBefore
        case stopFailed(ChatFailure)
        case takeBackFailed(ChatFailure)
        /// The server did not say who has the message: the agent can read it now. So it does not come back yet.
        case takeBackNotSure
        /// The agent read the message before the person took it back.
        case alreadyRead
        /// The turn ended before the agent read these messages. They are in the draft again. `isSure` is false
        /// when the agent can have read one of them.
        case messagesReturned(isSure: Bool)
        case tooManyFiles(limit: Int)
        /// The model cannot see all of the files. It knows their names.
        case filesNotSeen
        case nothingToCompact
        case compactFailed(ChatFailure?)
        case noteTooLong(limit: Int)
    }

    /// A message that waits until the agent reads it.
    public struct Steer: Sendable, Equatable, Identifiable {
        /// The server's id.
        public let id: String
        public let text: String
        public internal(set) var isTakingBack = false
        /// The key of its own turn. A newer turn can run when an answer comes.
        let key: String
        /// The server did not take it back when its turn ended.
        var isLeft = false
    }

    public struct State: Sendable, Equatable {
        public internal(set) var text = ""
        public internal(set) var files: [ChatDraftFile] = []
        /// Only for a new chat.
        public internal(set) var place = ChatPlace()
        /// Nil runs the server's default model.
        public internal(set) var model: ChatModelChoice?
        /// Nil is the model's default.
        public internal(set) var effort: String?
        public internal(set) var trustMode = ChatTrustMode.standard
        public internal(set) var isSending = false
        public internal(set) var isStopping = false
        public internal(set) var isCompacting = false
        public internal(set) var steers: [Steer] = []
        public internal(set) var approvals: [ChatApprovalCard] = []
        public internal(set) var question: ChatQuestionCard?
        public internal(set) var notice: Notice?
    }

    /// The most code points that a running turn takes in one message.
    static let longestSteer = 20_000

    public let chat: ChatModel
    public private(set) var state = State() {
        didSet { if state != oldValue { onChange?(state) } }
    }
    public var onChange: ((State) -> Void)?
    /// Gives the setup of a setup chat, just before each message that starts a turn. When it throws, the message
    /// does not go: without the setup, the agent would work as if nothing was set.
    public var setup: (@MainActor (ChatModel.State) async throws -> [String: ChatJSON]?)?

    private let client: ChatClient
    private let locale: @MainActor () -> String
    private let timeZone: @MainActor () -> String
    private let keys: @MainActor () -> [ProviderKey]?
    /// The explicit pick. The stored model of the chat counts only without one.
    public private(set) var pick: ChatModelPick?
    /// The pick is from an earlier page of the chat, and the stored chat is not here yet.
    private var isPickRestored = false
    /// The names of the keys that pay for turns of this phone, by the turn's id.
    private var turnPayers: [String: String] = [:]
    /// The key of the message that is on its way. Its turn can fail before the send has its answer.
    private var payerOnItsWay: String?
    private var isStarted = false

    /// The messages that can have arrived and that no chat shows yet, and the newest one that was refused. A send
    /// with the same content is the same message. Another send never ends the record of a lost one.
    private var unsent: [Unsent] = []
    /// The keys of the turns that this phone started, by the turn's id. A turn can come back after its stop failed
    /// on the server, so no key goes.
    private var turnKeys: [String: String] = [:]
    private var isSettling = false
    /// The tools that the person allowed in this chat.
    private var allowedTools: Set<String> = []
    /// Messages that the agent read before their own request had its answer.
    private var readSteers: Set<String> = []
    /// The texts of the messages that this phone sent into its turn, by the server's id.
    private var steerTexts: [String: String] = [:]
    /// Messages into a turn whose request got no answer. The server has no id to know a second one by, so a tap
    /// does not send one again. The turn's events show if the agent read it.
    private var unsureSteers: [(key: String, text: String)] = []
    /// Texts that came back while a message was on its way. They wait, so that its own words can leave the draft.
    private var held: [(texts: [String], notice: Notice?)] = []
    private var uploads: [UUID: (file: ChatFile, task: Task<Void, Never>)] = [:]
    private var cards: [UUID: String] = [:]
    private var outcomes: [String: ChatApprovalCard.Outcome] = [:]

    private struct Unsent {
        var message: ChatWrittenText
        var mediaIDs: [String]
        let turnID = UUID().uuidString.lowercased()
        let steerKey = UUID().uuidString.lowercased()
        var canHaveArrived = false
        /// The newest stored message when it first went.
        var after: Int?
        /// The server's time of the newest change in the person's chats before it went, when it began a new chat.
        /// The chat that it made is younger.
        var before: Date?
        /// The person's chats did not have it at the last look.
        var isMissing = false
        /// What the draft held.
        var draft: String?
        /// It is the newest message of the chat, sent again after its turn failed.
        var replacesLast = false
        /// It began a new chat.
        var isNewChat = false
        /// What it went out with. A repeat of a message that can have arrived keeps both.
        var model: ChatModelChoice?
        var effort: String?
        /// The server refused its key, so the person can move it to another payer.
        var keyFailed = false
    }

    /// What the person picked at the time of the tap.
    private struct Options {
        var model: ChatModelChoice?
        var effort: String?
        var trustMode: ChatTrustMode
        var place: ChatPlace
    }

    /// `locale` is the app's language. Without it, the server answers in Hebrew.
    /// `keys` gives the person's provider keys as the app knows them now, or nil before their first load.
    public init(
        chat: ChatModel, client: ChatClient, locale: @escaping @MainActor () -> String,
        timeZone: @escaping @MainActor () -> String = { TimeZone.current.identifier },
        keys: @escaping @MainActor () -> [ProviderKey]? = { nil }
    ) {
        self.chat = chat
        self.client = client
        self.locale = locale
        self.timeZone = timeZone
        self.keys = keys
        chat.onEvent = { [weak self] in self?.note($0) }
        chat.onState = { [weak self] in self?.chatChanged() }
    }

    public func start() {
        isStarted = true
        chat.start()
        chatChanged()
    }

    /// The page closed, or the app went to the background. A send that is on its way goes on.
    public func stop() {
        isStarted = false
        chat.stop()
    }

    // MARK: Draft

    public func setText(_ text: String) { state.text = text }
    public func setTrustMode(_ mode: ChatTrustMode) { state.trustMode = mode }
    public func dismissNotice() { state.notice = nil }

    public func setModel(_ model: ChatModelChoice?) {
        if case .blocked = state.notice { state.notice = nil }
        state.model = model
        if let effort = state.effort, model?.efforts.contains(effort) != true { state.effort = nil }
        (pick, isPickRestored) = (ChatModelPick(model: model, effort: state.effort), false)
    }

    public func setEffort(_ effort: String?) {
        if let effort, state.model?.efforts.contains(effort) != true { return }
        state.effort = effort
        pick = pick.map { ChatModelPick(model: $0.model, effort: effort, turn: $0.turn) }
    }

    /// Give a page that opens again the pick of its chat. Call it before `start`.
    public func restore(_ pick: ChatModelPick) {
        (state.model, state.effort) = (pick.model, pick.effort)
        (self.pick, isPickRestored) = (pick, true)
    }

    /// Whether the chat is new, so that the person can still pick its place.
    public var isNewChat: Bool {
        chat.state.conversationID == nil && chat.state.phase == .ready && !state.isSending
    }

    public func setRepository(_ repository: String?) {
        guard isNewChat, repository != state.place.repository else { return }
        state.place.repository = repository
        state.place.branch = nil
    }

    public func setBranch(_ branch: String?) {
        if isNewChat, state.place.repository != nil { state.place.branch = branch }
    }

    public func setEnvironment(_ id: String?) {
        if isNewChat { state.place.environmentID = id }
    }

    // MARK: Question

    // Answers that are on their way do not change: the card goes when the server has them.
    public func pick(_ label: String, question index: Int) {
        if !state.isSending { state.question?.pick(label, question: index) }
    }

    public func answer(_ text: String, question index: Int) {
        if !state.isSending { state.question?.write(text, question: index) }
    }

    /// Say that the person does not answer. The draft stays.
    public func declineQuestion() async {
        guard state.question != nil, canStartTurn else { return }
        await send(ChatWrittenText(ChatQuestionCard.declined), files: [], clearsDraft: false)
    }

    // MARK: Main button

    /// Whether a turn of this phone runs, so that it can stop. It does not depend on the draft.
    public var canStop: Bool { liveKey != nil && !state.isStopping }

    public var action: Action {
        if state.isSending || state.isStopping { return .busy }
        guard chat.state.phase == .ready else { return .none(.noChat) }
        if state.isCompacting { return .none(.compacting) }
        let hasText = !typed.isEmpty
        if chat.state.isWorking || chat.state.turnID != nil {
            guard let key = liveKey else { return .none(.turnOfAnotherDevice) }
            if !state.files.isEmpty { return .none(.filesDuringTurn) }
            guard hasText else { return .stop }
            if unsureSteers.contains(where: { $0.key == key && typed.contains($0.text) }) {
                return .none(.notConfirmed)
            }
            return typed.unicodeScalars.count > Self.longestSteer ? .none(.tooLong(limit: Self.longestSteer)) : .steer
        }
        if state.files.contains(where: { if case .failed = $0.status { true } else { false } }) {
            return .none(.failedFile)
        }
        if state.files.contains(where: { $0.status == .uploading }) { return .none(.uploading) }
        let hasAnswer = state.question?.hasAnswer ?? false
        let isEmpty = !hasText && !hasAnswer && state.files.isEmpty
        // A look sends nothing, so it needs no key.
        if mustLook, !isEmpty { return .check }
        if let reason = keyReason(state.model) { return .none(reason) }
        return isEmpty ? .none(.empty) : .send
    }

    /// Why the key of a model cannot pay for a turn. The pick stays: another one can cost Skynet credit.
    private func keyReason(_ model: ChatModelChoice?) -> Reason? {
        guard let model, let provider = model.keyProvider, let name = model.keyName, let keys = keys()
        else { return nil }
        guard keys.contains(where: { $0.provider == provider }) else { return .keyDeleted(name) }
        guard let key = keys.used(for: provider) else { return .keyIsOff(name) }
        return key.state == .works ? nil : .keyNotWorking(name)
    }

    /// Whether `sendAgain` can send: the message can have arrived, and nothing shows that it did.
    public var canSendAgain: Bool {
        action == .none(.notConfirmed)
            || (action == .check && lost.allSatisfy(\.isMissing) && keyReason(state.model) == nil)
    }

    /// Send the draft although the earlier message can have arrived. The agent can then get it two times, and in a
    /// new chat that can be a second paid turn. So it needs its own control, with words that say so.
    /// For a new chat it looks for the message one more time first.
    public func sendAgain() async {
        guard canSendAgain else { return }
        if action == .check { await sendDraft(isAgain: true) } else { await steer() }
    }

    /// A server that does not know the id of a message would make a second chat and a second paid turn.
    private var mustLook: Bool {
        chat.state.conversationID == nil && !client.repeatsSends && !lost.isEmpty
    }

    private var lost: [Unsent] { unsent.filter(\.canHaveArrived) }

    /// Whether the composer holds something that only this phone knows: a draft, answers, the settings of a new chat,
    /// a message on its way or the key of a running turn. Keep it then, also when its page closes.
    public var holdsWork: Bool {
        !typed.isEmpty || !state.files.isEmpty || state.isSending || state.isCompacting || !state.steers.isEmpty
            || !lost.isEmpty || liveKey != nil || state.question?.hasAnswer == true || (isNewChat && hasSettings)
    }

    private var hasSettings: Bool {
        state.place != ChatPlace() || state.model != nil || state.trustMode != .standard
    }

    /// Send the newest message again after its turn failed. The new turn takes the place of the failed one, as on
    /// the web. The draft stays.
    public func sendLastAgain() async {
        guard canStartTurn, let message = chat.newestTurnMessage, message.id != nil else { return }
        await send(ChatWrittenText(message), files: [], clearsDraft: false, replacing: message)
    }

    /// Do what `action` says. A second tap while the first one is on its way does nothing.
    public func tap() async {
        switch action {
        case .send, .check: await sendDraft(isAgain: false)
        case .steer: await steer()
        case .stop: await stopTurn()
        case .busy, .none: break
        }
    }

    private func sendDraft(isAgain: Bool) async {
        let message = state.question?.message(typed: typed) ?? ChatWrittenText(typed)
        await send(message, files: state.files, clearsDraft: true, isAgain: isAgain)
    }

    private var typed: String { state.text.trimmingCharacters(in: .whitespacesAndNewlines) }
    private var liveKey: String? {
        chat.state.turnID.flatMap { turnKeys[$0] }
    }
    private var canStartTurn: Bool {
        !state.isSending && !state.isStopping && !state.isCompacting && chat.state.phase == .ready
            && !chat.state.isWorking && chat.state.turnID == nil && keyReason(state.model) == nil
    }

    // MARK: Send

    private func send(
        _ text: ChatWrittenText, files: [ChatDraftFile], clearsDraft: Bool, isAgain: Bool = false,
        replacing last: ChatMessage? = nil
    ) async {
        state.isSending = true
        state.notice = nil
        defer { endSending() }
        // Everything of the tap is read here, before the first wait. The person can go on with the next message.
        let draft = clearsDraft ? state.text : nil
        var options = Options(
            model: state.model, effort: state.effort, trustMode: state.trustMode, place: state.place)
        let setup = setup
        var before: Date?
        if chat.state.conversationID == nil, !client.repeatsSends {
            before = await lookForLostMessage(isAgain: isAgain)
            if before == nil { return }
        }
        let message = withCards(text, files)
        let mediaIDs = last?.media.compactMap(\.id) ?? files.compactMap(\.stored?.id)
        let isNew = chat.state.conversationID == nil
        var sent =
            unsent.first { $0.message == message && $0.mediaIDs == mediaIDs && $0.replacesLast == (last != nil) }
            ?? Unsent(message: message, mediaIDs: mediaIDs, after: chat.newestMessageID)
        // The first time stays: the first send can still make its chat.
        if !sent.canHaveArrived { sent.before = before }
        (sent.draft, sent.isMissing, sent.replacesLast, sent.isNewChat) = (draft, false, last != nil, isNew)
        let pick = options.model
        let keepsModel = sent.canHaveArrived && !sent.keyFailed && keyReason(sent.model) == nil
        if keepsModel { (options.model, options.effort) = (sent.model, sent.effort) }
        unsent.removeAll { !$0.canHaveArrived || $0.turnID == sent.turnID }
        unsent.append(sent)
        if !lost.isEmpty, !client.repeatsSends, !isNew {
            // This server would start a second paid turn, so the stored chat must say first that it has no message.
            // It also must show a lost message before another one goes: the person did not see its turn.
            // A reply that streamed here gets its own id only now, so the messages that start turns count.
            let newest = chat.newestTurnMessage?.id
            guard await chat.reload() else {
                state.notice = .notConfirmed
                return
            }
            if sent.canHaveArrived, isStored(sent) {
                // The turn that runs can belong to a newer message of another device.
                accept(sent, turnID: chat.newestTurnMessage?.text == message.text ? chat.state.turnID : nil)
                return
            }
            guard chat.newestTurnMessage?.id == newest, chat.state.turnID == nil, !lost.contains(where: isStored)
            else {
                state.notice = .newerMessages
                return
            }
        }
        var row = ChatMessage(role: .user, text: message.text)
        row.modelParts = message.parts
        row.media = last?.media ?? files.compactMap { file in
            guard let stored = file.stored else { return nil }
            var fields = ChatFields([
                "id": .string(stored.id), "name": .string(stored.name), "kind": .string(file.kind.rawValue),
                "card": cards[file.id].map(ChatJSON.string) ?? .null,
            ])
            return ChatToolMedia(&fields)
        }
        if keepsModel, sent.model?.keyProvider != pick?.keyProvider {
            // Nobody but the person changes who pays. The pick shows the payer first, and the next tap sends.
            setModel(sent.model)
            setEffort(sent.effort)
            state.notice = .keepsModel(sent.model?.keyName)
            return
        }
        // Read for each send, also for a repeat: the server did not run the first one, and the setup can be newer.
        let wizardState: [String: ChatJSON]?
        do {
            wizardState = try await setup?(chat.state)
        } catch {
            state.notice = .notSent(ChatFailure(error))
            return
        }
        // The look can take long, and the key can fail in the meantime.
        if let reason = keyReason(options.model) {
            state.notice = .blocked(reason)
            return
        }
        (sent.model, sent.effort, sent.keyFailed) = (options.model, options.effort, false)
        for index in unsent.indices where unsent[index].turnID == sent.turnID { unsent[index] = sent }
        payerOnItsWay = options.model?.keyName
        defer { payerOnItsWay = nil }
        do {
            let turnID = try await chat.send(
                row, replacesLast: sent.replacesLast, client.send(request(sent, row.media, options, wizardState)))
            accept(sent, turnID: turnID)
            if turnID == nil {
                if isNew { state.notice = .sentBefore } else { await chat.refresh() }
            }
        } catch {
            await refuse(ChatFailure(error), sent)
        }
    }

    private func isStored(_ sent: Unsent) -> Bool {
        chat.hasMessage(sent.message.text, media: sent.mediaIDs, after: sent.after)
    }

    /// Forget the lost messages that the chat shows now. A draft that still holds one goes, so that no tap sends it
    /// a second time.
    private func endLostMessages() {
        guard !state.isSending, chat.state.conversationID != nil else { return }
        for sent in lost where !sent.isNewChat && isStored(sent) {
            unsent.removeAll { $0.turnID == sent.turnID }
            if let id = chat.state.turnID, chat.newestTurnMessage?.text == sent.message.text {
                turnKeys[id] = sent.steerKey
                turnPayers[id] = sent.model?.keyName
            }
            guard sent.draft == state.text, state.files.map({ $0.stored?.id }) == sent.mediaIDs else { continue }
            emptyDraft(sent)
            if state.notice == .notConfirmed || state.notice == .newerMessages { state.notice = nil }
        }
    }

    private func emptyDraft(_ sent: Unsent) {
        state.files.removeAll { file in
            guard let id = file.stored?.id, sent.mediaIDs.contains(id) else { return false }
            cards[file.id] = nil
            return true
        }
        if state.text == sent.draft { state.text = "" }
    }

    private func endSending() {
        state.isSending = false
        // Before the held texts change the draft.
        endLostMessages()
        let held = held
        self.held = []
        for item in held {
            // What the send says is more important.
            returnToDraft(item.texts, state.notice == nil ? item.notice : nil)
        }
        chatChanged()
    }

    /// The time of the newest change in the person's chats, when the draft may go. Nil when it must stay: the lost
    /// message is found, nobody can say where it is, or the person did not ask to send again.
    private func lookForLostMessage(isAgain: Bool) async -> Date? {
        // The one of the draft first.
        let lost = lost.filter { $0.draft == state.text } + lost.reversed().filter { $0.draft != state.text }
        do {
            let chats = try await client.history.chats(search: "", limit: ChatHistoryClient.largestPage, offset: 0)
                .compactMap { $0 }
            let newest = chats.compactMap(\.updatedAt).max() ?? .distantPast
            guard let before = lost.map({ $0.before ?? .distantPast }).min() else { return newest }
            var pages: [(page: ChatPage, created: Date)] = []
            for summary in chats {
                guard let created = summary.createdAt, created > before else { continue }
                let page = try await client.history.page(summary.id, limit: ChatModel.pageSize, before: nil)
                pages.append((page, created))
            }
            for sent in lost {
                let found = pages.filter { page, created in
                    guard !page.hasMore, let first = page.messages.first else { return false }
                    return created > sent.before ?? .distantPast && first.role == .user
                        && first.text == sent.message.text && first.media.compactMap(\.id) == sent.mediaIDs
                }
                // Two chats with the same words are no proof: another device can have made one of them.
                if found.count == 1 {
                    chat.openStored(found[0].page)
                    accept(sent, turnID: chat.state.turnID)
                    return nil
                }
            }
            for index in unsent.indices where unsent[index].canHaveArrived { unsent[index].isMissing = true }
            if isAgain { return newest }
            state.notice = keyReason(state.model).map(Notice.blocked) ?? .notFound
        } catch {
            state.notice = lost.isEmpty ? .notSent(ChatFailure(error)) : .notConfirmed
        }
        return nil
    }

    private func request(
        _ sent: Unsent, _ media: [ChatToolMedia], _ options: Options, _ wizardState: [String: ChatJSON]?
    ) -> ChatTurnRequest {
        var mediaCards: [String: String] = [:]
        for file in media { if let id = file.id, let card = file.card { mediaCards[id] = card } }
        return ChatTurnRequest(
            message: sent.message.text, conversationID: chat.state.conversationID, clientTurnID: sent.turnID,
            steerKey: sent.steerKey, model: options.model?.id, reasoningEffort: options.effort,
            trustMode: options.trustMode.rawValue, allowedTools: allowedTools, locale: locale(), timeZone: timeZone(),
            mediaIDs: sent.mediaIDs, mediaCards: mediaCards, modelParts: sent.message.parts,
            seenMessageID: chat.newestMessageID, place: options.place, replacesLast: sent.replacesLast,
            wizardState: wizardState)
    }

    /// Each document gets a card in the text, which names its path in the chat's workspace, as on the web.
    private func withCards(_ text: ChatWrittenText, _ files: [ChatDraftFile]) -> ChatWrittenText {
        var message = text
        for file in files where file.kind == .document {
            guard let stored = file.stored else { continue }
            let card = cards[file.id] ?? UUID().uuidString.lowercased()
            cards[file.id] = card
            let name = file.name.replacingOccurrences(of: "[\"<>\\r\\n]", with: "_", options: .regularExpression)
            let storedName = ["", ".", ".."].contains(stored.name) ? "file" : stored.name
            let path = "attachments/\(stored.id)/\(storedName)"
                .replacingOccurrences(of: "</attached_file>", with: "</attached_file >")
            message.add(message.text.isEmpty ? "" : "\n\n")
            message.add("<attached_file name=\"\(name)\" id=\"\(card)\">\npath: \(path)\n</attached_file>")
        }
        return message
    }

    /// The server has the message, so the draft can go. Text that the person wrote in the meantime stays.
    private func accept(_ sent: Unsent, turnID: String?) {
        // A lost message that began a new chat has a chat of its own, and this one never shows it.
        let isStored = chat.state.conversationID != nil
        unsent.removeAll { $0.turnID == sent.turnID || ($0.isNewChat && isStored) }
        if let turnID {
            turnKeys[turnID] = sent.steerKey
            turnPayers[turnID] = sent.model?.keyName
            // The person can pick another model while the message is on its way. That pick did not go out yet.
            if pick != nil, pick?.model == sent.model { pick?.turn = chat.newestTurnMessage?.id }
        }
        (unsureSteers, readSteers, steerTexts) = ([], [], [:])
        state.approvals = []
        state.question = nil
        emptyDraft(sent)
    }

    private func refuse(_ failure: ChatFailure, _ sent: Unsent) async {
        let key = sent.model?.keyName
        if Notice(refusal: failure, key: key) != nil {
            for index in unsent.indices where unsent[index].turnID == sent.turnID { unsent[index].keyFailed = true }
        }
        switch failure {
        case .unreachable, .unreadable:
            for index in unsent.indices where unsent[index].turnID == sent.turnID {
                unsent[index].canHaveArrived = true
            }
            state.notice = .notConfirmed
        case .refused(402, _), .refused(_, "billing.insufficient_funds"):
            state.notice = .emptyBalance
        case .refused(409, _):
            // The stream gives only the status, and 409 also means a full storage. Only the chat can tell.
            let newest = chat.newestMessageID
            await chat.refresh()
            state.notice =
                chat.newestMessageID == newest
                ? Notice(refusal: failure, key: key) ?? .refused(failure) : .newerMessages
        case .refused:
            state.notice = Notice(refusal: failure, key: key) ?? .refused(failure)
        }
    }

    // MARK: Running turn

    private func steer() async {
        guard let key = liveKey else { return }
        let text = typed, draft = state.text
        state.isSending = true
        state.notice = nil
        do {
            let id = try await client.steer(text, steerKey: key)
            steerTexts[id] = text
            unsureSteers.removeAll { text.contains($0.text) }
            if state.text == draft { state.text = "" }
            // The turn can be over. The end of its messages asks for this one too.
            if !readSteers.contains(id) { state.steers.append(Steer(id: id, text: text, key: key)) }
        } catch {
            let failure = ChatFailure(error)
            if case .refused = failure {
                state.notice = .refused(failure)
            } else {
                unsureSteers.append((key, text))
                state.notice = .notConfirmed
            }
        }
        endSending()
    }

    /// The agent read a message whose request got no answer, so it leaves the draft.
    private func confirmSteer(_ index: Int) {
        let text = unsureSteers.remove(at: index).text
        if typed == text { state.text = "" }
        if state.notice == .notConfirmed { state.notice = nil }
    }

    /// Whether `text`, which the agent read, has the message `lost` beside the ones in `known`. The server joins
    /// messages with an empty line.
    private static func has(_ lost: String, in text: String, beside known: some Sequence<String>) -> Bool {
        var rest = text
        for text in known { if let place = rest.range(of: text) { rest.removeSubrange(place) } }
        return "\n\n\(rest)\n\n".contains("\n\n\(lost)\n\n")
    }

    /// The turn of these messages is over, so no event tells about them any more.
    private func endUnsureSteers() {
        guard !state.isSending else { return }
        for index in unsureSteers.indices.reversed() where unsureSteers[index].key != liveKey {
            let lost = unsureSteers[index].text
            if chat.newestTurnSteers.contains(where: { Self.has(lost, in: $0, beside: steerTexts.values) }) {
                confirmSteer(index)
            } else {
                unsureSteers.remove(at: index)
                if typed.contains(lost), state.notice == nil || state.notice == .notConfirmed {
                    state.notice = .messagesReturned(isSure: false)
                }
            }
        }
    }

    /// Stop the turn. Its text so far stays.
    public func stopTurn() async {
        guard canStop, let id = chat.state.turnID, let key = liveKey else { return }
        state.isStopping = true
        state.notice = nil
        do {
            try await client.stop(steerKey: key)
            chat.turnWasStopped(id)
        } catch {
            // A turn that ended in the meantime needs no stop.
            if chat.state.turnID == id { state.notice = .stopFailed(ChatFailure(error)) }
        }
        state.isStopping = false
        chatChanged()
    }

    /// Take a message back into the draft, when the agent did not read it yet.
    public func takeBack(_ id: String) async {
        guard let index = state.steers.firstIndex(where: { $0.id == id }), !state.steers[index].isTakingBack
        else { return }
        let key = state.steers[index].key
        // The end of its turn asks for it already.
        if isSettling, key != liveKey { return }
        state.steers[index].isTakingBack = true
        state.notice = nil
        // A notice of the meantime belongs to something newer.
        func tell(_ notice: Notice) { if state.notice == nil { state.notice = notice } }
        // The turn can have ended in the meantime.
        defer { chatChanged() }
        do {
            let answer = try await client.withdraw([id], steerKey: key)
            // The turn's event can say first that the agent read it.
            guard let index = state.steers.firstIndex(where: { $0.id == id }) else { return tell(.alreadyRead) }
            if answer.ids.contains(id) {
                returnToDraft([state.steers.remove(at: index).text], nil)
            } else if answer.delivered.contains(id) {
                tell(.alreadyRead)
                state.steers.remove(at: index)
            } else {
                // The agent takes it now, or an earlier request with a lost answer took it back. It stays here
                // until the event or the end of the turn tells, so that it never goes both ways.
                tell(.takeBackNotSure)
                state.steers[index].isTakingBack = false
            }
        } catch {
            guard let index = state.steers.firstIndex(where: { $0.id == id }) else { return }
            state.steers[index].isTakingBack = false
            tell(.takeBackFailed(ChatFailure(error)))
        }
    }

    private func returnToDraft(_ texts: [String], _ notice: Notice?) {
        guard !state.isSending else { return held.append((texts, notice)) }
        state.text = (texts + (typed.isEmpty ? [] : [state.text])).joined(separator: "\n\n")
        if let notice { state.notice = notice }
    }

    /// Ask for the messages that the agent did not read before their turn ended. The server still holds them.
    private func settle() {
        guard isStarted, !chat.state.isOffline, !isSettling else { return }
        // After a failure, the quiet chat asks again, and not each event of a newer turn.
        let left = state.steers.filter {
            $0.key != liveKey && !$0.isTakingBack && !($0.isLeft && chat.state.isWorking)
        }
        guard let key = left.first?.key else { return }
        isSettling = true
        let ids = left.filter { $0.key == key }.map(\.id)
        Task {
            let answer = try? await client.withdraw(ids, steerKey: key)
            isSettling = false
            guard let answer else {
                for index in state.steers.indices where ids.contains(state.steers[index].id) {
                    state.steers[index].isLeft = true
                }
                return
            }
            // An event can say in the meantime that the agent read one of them.
            let unread = state.steers.filter { ids.contains($0.id) && !answer.delivered.contains($0.id) }
            state.steers.removeAll { ids.contains($0.id) }
            if !unread.isEmpty {
                returnToDraft(
                    unread.map(\.text), .messagesReturned(isSure: unread.allSatisfy { answer.ids.contains($0.id) }))
            }
            chatChanged()
        }
    }

    // MARK: Approvals

    /// Pick an answer. One that counts for more than this call waits for `confirmApproval`, so a double tap on it
    /// allows nothing. A second answer while the first one is on its way does nothing.
    public func choose(_ choice: ChatApprovalChoice, approval id: String, note: String = "") async {
        guard let index = openCard(id), state.approvals[index].choices.contains(choice) else { return }
        if choice.needsConfirmation {
            state.approvals[index].phase = .confirming(choice)
        } else {
            await answer(choice, id, note)
        }
    }

    public func confirmApproval(_ id: String) async {
        guard let index = openCard(id), case let .confirming(choice) = state.approvals[index].phase else { return }
        await answer(choice, id, "")
    }

    public func cancelConfirmation(_ id: String) {
        guard let index = openCard(id), case .confirming = state.approvals[index].phase else { return }
        state.approvals[index].phase = .open
    }

    public func dismissApproval(_ id: String) {
        guard let index = state.approvals.firstIndex(where: { $0.id == id }),
            case .closed = state.approvals[index].phase
        else { return }
        // The chat can still list a question that the server forgot. It must not ask again.
        if state.approvals.remove(at: index).isForgotten, outcomes[id] == nil { outcomes[id] = .turnEnded }
    }

    private func openCard(_ id: String) -> Int? {
        state.approvals.firstIndex { card in
            guard card.id == id else { return false }
            switch card.phase {
            case .open, .confirming, .failed: return true
            case .sending, .sent, .closed: return false
            }
        }
    }

    private func answer(_ choice: ChatApprovalChoice, _ id: String, _ note: String) async {
        guard let index = openCard(id) else { return }
        let note = choice.takesNote ? note.trimmingCharacters(in: .whitespacesAndNewlines) : ""
        // The server would cut a longer note with no word.
        guard note.unicodeScalars.count <= ChatApprovalCard.longestNote else {
            state.notice = .noteTooLong(limit: ChatApprovalCard.longestNote)
            return
        }
        state.approvals[index].phase = .sending(choice)
        state.approvals[index].attempts.insert(choice.approves)
        state.approvals[index].answer = choice.approves
        let result: ChatApprovalCard.Phase
        var isForgotten = false
        do {
            let isTaken = try await client.approve(
                id, approved: choice.approves, forChat: choice == .forChat, note: note.isEmpty ? nil : note)
            result = isTaken ? .sent(choice) : .closed(.turnEnded)
            isForgotten = !isTaken
        } catch ChatFailure.refused(404, _) {
            result = .closed(.turnEnded)
            isForgotten = true
        } catch {
            result = .failed(ChatFailure(error))
        }
        // The turn's event can be faster than the answer, and it is the truth.
        guard let index = state.approvals.firstIndex(where: { $0.id == id }),
            case .sending = state.approvals[index].phase
        else { return }
        state.approvals[index].phase = result
        state.approvals[index].isForgotten = isForgotten
        chatChanged()
    }

    private func syncApprovals() {
        let waiting = chat.state.approvals
        for approval in waiting
        where outcomes[approval.id] == nil && !state.approvals.contains(where: { $0.id == approval.id }) {
            state.approvals.append(ChatApprovalCard(approval))
        }
        for index in state.approvals.indices.reversed() {
            let card = state.approvals[index]
            let isWaiting = waiting.contains { $0.id == card.id }
            switch card.phase {
            case .closed(.turnEnded) where outcomes[card.id] == nil:
                // The turn came again from its first event.
                if isWaiting, !card.isForgotten { state.approvals[index].phase = .open }
            case let .closed(end) where end != .turnEnded:
                break
            default:
                // The turn's word is the truth, also for a card that closed without it.
                if let outcome = outcomes[card.id] {
                    if case let .answered(approved) = outcome, card.answer == approved {
                        // The feed shows it already.
                        state.approvals.remove(at: index)
                    } else {
                        // Also an earlier answer of this phone that seemed to fail, and that the person changed.
                        state.approvals[index].phase = .closed(outcome)
                    }
                    // A lost turn can still run, so its cards stay.
                } else if !isWaiting, chat.state.turnID == nil {
                    state.approvals[index].phase = .closed(.turnEnded)
                }
            }
        }
    }

    // MARK: News of the chat

    private func note(_ event: ChatEvent) {
        switch event {
        case let .approvalResolved(id, tool, approved, forChat, _, expired):
            if approved, forChat { allowedTools.insert(tool) }
            let isMine = state.approvals.first { $0.id == id }?.attempts.contains(approved) ?? false
            outcomes[id] =
                expired ? .expired : isMine ? .answered(approved: approved) : .answeredElsewhere(approved: approved)
        case let .approvalExpired(id):
            outcomes[id] = .expired
        case let .toolEnd(end):
            // A subagent that stops ends its call with no answer.
            if outcomes[end.id] == nil, state.approvals.contains(where: { $0.id == end.id }) {
                outcomes[end.id] = .turnEnded
            }
        case let .steerApplied(ids, text, _):
            readSteers.formUnion(ids)
            state.steers.removeAll { ids.contains($0.id) }
            let known = ids.compactMap { steerTexts[$0] }
            let index = unsureSteers.firstIndex { Self.has($0.text, in: text, beside: known) }
            if let index { confirmSteer(index) }
        case let .failure(code, _, _):
            // The server sends this code only when the call on the key failed.
            if code == "agent.own_key.failed", let id = chat.state.turnID,
                let key = turnPayers[id] ?? payerOnItsWay
            {
                state.notice = .keyTurnFailed(key)
            }
        case let .mediaNotice(ids) where !ids.isEmpty:
            state.notice = .filesNotSeen
        default:
            break
        }
    }

    /// A chat that ran on a key opens with that key, so that its next message does not cost Skynet credit.
    private func takeStoredKey() {
        if isPickRestored, chat.state.phase == .ready {
            isPickRestored = false
            // The pick went out with a turn, and another device made a newer one. Its model is the newest truth,
            // but a key of another person says nothing about this one.
            if let turn = pick?.turn, let newest = chat.newestTurnMessage?.id, newest != turn,
                let model = chat.newestTurnModel,
                chat.ownKeyModel != nil || ChatModelChoice(storedOnKey: model) == nil
            {
                (pick, state.model, state.effort) = (nil, nil, nil)
            }
        }
        guard pick == nil, state.model == nil, let model = chat.ownKeyModel else { return }
        state.model = ChatModelChoice(storedOnKey: model)
    }

    private func chatChanged() {
        takeStoredKey()
        endLostMessages()
        syncApprovals()
        // The card keeps its picks while the live copy of the chat becomes the stored one.
        if chat.state.question?.id != state.question?.id {
            state.question = chat.state.question.map(ChatQuestionCard.init)
        }
        endUnsureSteers()
        settle()
    }

    // MARK: Files

    /// Add the files that the message has room for, and upload them.
    public func add(_ files: [ChatFile]) {
        for file in files {
            guard let id = reserve(file.name, file.kind) else { return }
            fill(id, .success(file))
        }
    }

    /// Hold the place of a file that the app still reads or writes again. The message waits for it. Nil when the
    /// message has no room. End each one with `fill`.
    public func reserve(_ name: String, _ kind: ChatFile.Kind) -> UUID? {
        guard state.files.count < ChatFileLimit.filesPerMessage else {
            state.notice = .tooManyFiles(limit: ChatFileLimit.filesPerMessage)
            return nil
        }
        let name = ChatFileName.make(name, kind, beside: state.files.map(\.name))
        let file = ChatDraftFile(id: UUID(), name: name, kind: kind)
        state.files.append(file)
        return file.id
    }

    /// The bytes of a reserved file, or why there are none. It does nothing for a file that the person removed.
    public func fill(_ id: UUID, _ content: Result<ChatFile, ChatDraftFile.Problem>) {
        guard let index = state.files.firstIndex(where: { $0.id == id }), state.files[index].status == .uploading,
            uploads[id] == nil
        else { return }
        switch content {
        case let .failure(problem):
            state.files[index].status = .failed(problem)
        case var .success(file):
            // The bytes can be of another kind than the ending says.
            let others = state.files.filter { $0.id != id }.map(\.name)
            file.name = ChatFileName.make(state.files[index].name, file.kind, file.data, beside: others)
            state.files[index].name = file.name
            state.files[index].byteCount = file.data.count
            let limit = ChatFileLimit.bytes(file.kind)
            if file.data.count > limit {
                state.files[index].status = .failed(.tooLarge(limit: limit))
            } else if file.kind == .image, !ChatPhotoRule.isServerImage(file.data) {
                state.files[index].status = .failed(.unsupported)
            } else {
                upload(file, id)
            }
        }
    }

    public func retryUpload(_ id: UUID) {
        guard let index = state.files.firstIndex(where: { $0.id == id }), state.files[index].canRetry,
            let file = uploads[id]?.file
        else { return }
        state.files[index].status = .uploading
        upload(file, id)
    }

    /// Take a file out of the draft. A message on its way keeps its files.
    public func removeFile(_ id: UUID) {
        guard !state.isSending, let index = state.files.firstIndex(where: { $0.id == id }) else { return }
        let stored = state.files.remove(at: index).stored?.id
        uploads.removeValue(forKey: id)?.task.cancel()
        cards[id] = nil
        // A message that can have arrived still needs the file.
        guard let stored, !lost.contains(where: { $0.mediaIDs.contains(stored) }) else { return }
        Task { try? await client.deleteFile(stored) }
    }

    private func upload(_ file: ChatFile, _ id: UUID) {
        let task = Task {
            let result: Result<ChatStoredFile, any Error>
            do { result = .success(try await client.upload(file)) } catch { result = .failure(error) }
            guard let index = state.files.firstIndex(where: { $0.id == id }) else {
                // The person removed it while it went. The server drops it too, if this fails.
                if case let .success(stored) = result { try? await client.deleteFile(stored.id) }
                return
            }
            switch result {
            case let .success(stored):
                state.files[index].stored = stored
                state.files[index].status = .ready
                uploads[id] = nil
            case let .failure(error):
                state.files[index].status = .failed(Self.problem(ChatFailure(error), file.kind))
            }
        }
        uploads[id] = (file, task)
    }

    private static func problem(_ failure: ChatFailure, _ kind: ChatFile.Kind) -> ChatDraftFile.Problem {
        switch failure {
        case .refused(413, _): .tooLarge(limit: ChatFileLimit.bytes(kind))
        case .refused(415, _): .unsupported
        case .refused(409, _): .storageFull
        default: .failed(failure)
        }
    }

    // MARK: Compact

    public var canCompact: Bool { canStartTurn && chat.state.conversationID != nil }

    /// Condense the older messages now. A lost connection ends it, and only the person starts it again.
    public func compact() async {
        guard canCompact, let id = chat.state.conversationID else { return }
        state.isCompacting = true
        state.notice = nil
        var notice: Notice? = .compactFailed(.unreachable)
        do {
            let events = try await client.compact(
                conversationID: id, model: state.model?.id, reasoningEffort: state.effort)
            for try await event in events {
                switch event {
                case .compaction: notice = nil
                case .compactionError: notice = .compactFailed(nil)
                case .failure("nothing_to_compact", _, _): notice = .nothingToCompact
                case let .failure(code, _, _): notice = Self.compactNotice(.refused(status: 200, code: code))
                default: break
                }
            }
        } catch {
            if notice != nil { notice = Self.compactNotice(ChatFailure(error)) }
        }
        await chat.refresh()
        if let notice { state.notice = notice }
        state.isCompacting = false
        chatChanged()
    }

    private static func compactNotice(_ failure: ChatFailure) -> Notice {
        switch failure {
        case .refused(402, _), .refused(_, "billing.insufficient_funds"): .emptyBalance
        default: .compactFailed(failure)
        }
    }
}
