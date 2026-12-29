import Foundation
import Observation
import SkynetCore

/// The "New chat" sheet: the place, and for a computer its choices and the start.
///
/// After a lost answer it sends nothing to that computer until the computer says what became of the
/// start, also after another place, a new connection or a new sheet. When the computer does not know it either,
/// a new sheet says so and lets the person decide.
@MainActor
@Observable
final class ComputerNewChatModel {
    enum Place: Hashable {
        case cloud
        case computer(String)
    }

    enum Sending {
        case no
        /// Face ID, or the start is on its way.
        case working
        /// The phone asks the computer what became of the start.
        case asking
        /// Nobody knows if the chat started. The person can only ask again or close the sheet.
        case unknown
    }

    struct Started: Hashable {
        let computerID: String
        let chatID: String
    }

    let computers: ComputersModel
    private(set) var place = Place.cloud
    /// It is only in memory, and it stays when the place changes.
    var text = ""
    /// The app sets it when the person gives or takes back the AI consent.
    var hasConsent: Bool

    private(set) var access = ComputerChatsModel.Access.locked
    private(set) var connection = RelayState.connecting
    /// The last report. A failed load keeps it.
    private(set) var report: ComputerNewChatReport?
    private(set) var loadFailure: RelayFailure?
    private(set) var target: ComputerNewChatTarget?
    /// Nothing until the person chooses a folder, because each folder has its last choices.
    private(set) var settings: ComputerNewChatSettings?
    /// The choices that were gone. The screen says so until the person chooses again.
    private(set) var gone: Set<ComputerNewChatPart> = []

    private(set) var sending = Sending.no
    private(set) var problem: ComputerNewChatProblem?
    /// The new chat. The app opens it.
    private(set) var started: Started?

    @ObservationIgnored private let connect: (SavedComputer) -> (any ComputerNewChatLink)?
    @ObservationIgnored private let language: String
    @ObservationIgnored private let timeZone: String
    @ObservationIgnored private var link: (any ComputerNewChatLink)?
    /// The pairing of the link. A later pairing with the same computer is another one.
    @ObservationIgnored private var computer: SavedComputer?
    /// How many times a connection opened.
    @ObservationIgnored private var connects = 0
    @ObservationIgnored private var events: Task<Void, Never>?
    /// An answer counts only in the visit to the computer in which its question started.
    @ObservationIgnored private var visit = 0
    /// Only the answer to the newest read counts.
    @ObservationIgnored private var read = 0
    @ObservationIgnored private var isAsking = false
    @ObservationIgnored private(set) var isClosed = false
    /// The computer whose page is below the sheet.
    @ObservationIgnored private var home: String?
    /// The id of the next start on each computer. It changes only after a chat started with it.
    @ObservationIgnored private var turnIDs: [String: String] = [:]
    /// The starts of an earlier sheet that the computer does not know. The person read that, and can send.
    private var unsure: Set<String> = []
    /// The most starts to keep for a computer that never knows the result. The oldest goes first.
    private static let maxLost = 20
    /// The starts with no known result on each computer, the newest last. They outlive the sheet, because the
    /// draft does too.
    private var lost: [String: [Start]] {
        get { computers.unfinishedStarts }
        set { computers.unfinishedStarts = newValue }
    }

    init(
        computers: ComputersModel, hasConsent: Bool, language: String,
        timeZone: String = TimeZone.current.identifier,
        connect: @escaping (SavedComputer) -> (any ComputerNewChatLink)?
    ) {
        self.computers = computers
        self.hasConsent = hasConsent
        self.language = language
        self.timeZone = timeZone
        self.connect = connect
    }

    // MARK: - Place

    /// The paired computers. An offline one is here too, in gray.
    var rows: [ComputersModel.Row] { (computers.rows ?? []).filter { $0.status != .notPaired } }

    var canChange: Bool { sending == .no && started == nil && !isClosed }

    func canSelect(_ place: Place) -> Bool {
        guard canChange else { return false }
        guard case .computer(let id) = place else { return true }
        return rows.contains { $0.id == id && $0.status == .online }
    }

    /// Changes the place. A computer asks for Face ID when its key is not open.
    func select(_ place: Place) async {
        guard place != self.place, canSelect(place) else { return }
        await show(place)
    }

    /// Starts on the computer whose page is open. It can be offline, and the list is not here yet.
    func start(on computerID: String) async {
        guard place == .cloud, canChange else { return }
        home = computerID
        await show(.computer(computerID))
    }

    private func show(_ place: Place) async {
        leave()
        self.place = place
        await openComputer()
    }

    /// Asks for Face ID or the passcode, then connects.
    func openComputer() async {
        guard case .computer(let id) = place, access != .open, !isAsking, !isClosed else { return }
        isAsking = true
        let visit = visit
        var failure: (any Error)?
        do { try await computers.services.unlock.unlock(id) } catch { failure = error }
        guard visit == self.visit else { return }
        isAsking = false
        if let failure {
            access = failure as? UnlockFailure == .noPasscode ? .noPasscode : .locked
            return
        }
        access = .open
        follow()
    }

    /// Tries again at once.
    func retry() async {
        switch connection {
        case .stopped:
            // The key locks after some minutes, and there is no connection without it.
            guard isLocked else { return follow() }
            access = .locked
            await openComputer()
        case .connected: await load()
        case .connecting, .waiting: await link?.retry()
        }
    }

    /// Ends the use of this model, for example when the sheet closes or at sign-out. The next sheet asks what
    /// became of a start on its way.
    func close() {
        isClosed = true
        leave()
        text = ""
        sending = .no
        // The sheet can open another computer, but the page below it must not change.
        if started == nil, let home, let current = computers.current, current.computer.id != home {
            computers.select(home)
        }
    }

    /// Forgets everything of the computer.
    private func leave() {
        visit += 1
        isAsking = false
        events?.cancel()
        events = nil
        link = nil
        computer = nil
        access = .locked
        connection = .connecting
        problem = nil
        forget()
    }

    private func forget() {
        read += 1
        report = nil
        loadFailure = nil
        target = nil
        settings = nil
        gone = []
    }

    // MARK: - Connection

    private func follow() {
        guard !isClosed, case .computer(let id) = place,
            let computer = try? computers.services.store.pairings().first(where: { $0.id == id })
        else { return }
        events?.cancel()
        self.computer = computer
        guard let link = connect(computer) else {
            self.link = nil
            connection = .stopped(.unreachable)
            if isLocked { access = .locked }
            return
        }
        self.link = link
        connection = .connecting
        events = Task { [weak self] in
            for await event in await link.events() {
                guard !Task.isCancelled else { return }
                self?.handle(event)
            }
            guard !Task.isCancelled else { return }
            self?.end()
        }
    }

    private func handle(_ event: ComputerNewChatEvent) {
        // Nothing of a computer that removed this phone may come back.
        if connection == .stopped(.removed) { return }
        guard case .state(let state) = event else {
            Task { await load() }
            return
        }
        connection = state
        switch state {
        case .connected:
            connects += 1
            Task { await load() }
            Task { await askAgain() }
        case .stopped(let failure):
            if failure == .removed { removed() }
            giveUpAsking()
        case .connecting, .waiting: break
        }
    }

    /// The app closed the computer.
    private func end() {
        if case .stopped = connection { return }
        connection = .stopped(.unreachable)
        if isLocked { access = .locked }
        forget()
        giveUpAsking()
    }

    /// The keys and the choices have no use now, and this phone must not show the folders any more.
    private func removed() {
        forget()
        // It can offer a chat that this phone cannot open any more.
        problem = nil
        // The old connection must not act on a new pairing.
        if isPaired, let computer { try? computers.services.store.delete(computer.id) }
        Task { [computers] in await computers.load() }
    }

    /// The key of the computer needs Face ID again.
    private var isLocked: Bool {
        guard case .computer(let id) = place else { return false }
        return !computers.services.unlock.isOpen(id)
    }

    /// The pairing of the link is still there.
    private var isPaired: Bool {
        guard let computer else { return false }
        return (try? computers.services.store.pairings().contains(computer)) == true
    }

    // MARK: - Choices

    /// Reads what the computer can run.
    func load() async {
        guard let link else { return }
        read += 1
        let read = read
        do {
            let report = try await link.report()
            guard read == self.read else { return }
            loadFailure = nil
            apply(report)
        } catch {
            guard read == self.read else { return }
            let failure = error as? RelayFailure ?? .unreachable
            // An older app on the computer does not have these commands.
            if case .refused("not_supported", _) = failure {
                loadFailure = .updateNeeded(.computer)
            } else {
                loadFailure = failure
            }
        }
    }

    private func apply(_ report: ComputerNewChatReport) {
        self.report = report
        guard let target else { return }
        let place = report.settle(target)
        self.target = place.target
        if let part = place.gone { gone.insert(part) }
        if place.target == nil {
            settings = nil
            gone = [.folder]
        } else {
            restore(settings)
        }
    }

    /// Takes the choices from before. A list that is not complete changes none of them.
    private func restore(_ wanted: ComputerNewChatSettings?) {
        if let wanted, report?.isUnsure(of: wanted) == true {
            settings = wanted
        } else {
            settle(wanted)
        }
    }

    private func settle(_ wanted: ComputerNewChatSettings?) {
        guard let result = report?.settle(wanted) else { return }
        settings = result.settings
        gone.formUnion(result.gone)
    }

    func choose(folder id: String) {
        guard canChange, report?.folders.contains(where: { $0.id == id }) == true else { return }
        choose(.folder(id))
    }

    /// Starts with the default branch.
    func choose(repository id: String) {
        guard canChange, let target = report?.settle(.repository(id, branch: nil)).target else { return }
        choose(target)
    }

    func choose(branch: String) {
        guard canChange, case .repository(let id, _) = target,
            report?.repositories.first(where: { $0.id == id })?.branches.contains(branch) == true
        else { return }
        target = .repository(id, branch: branch)
        problem = nil
        gone.remove(.branch)
    }

    /// Another folder brings its own last choices, or the defaults of the computer.
    private func choose(_ target: ComputerNewChatTarget) {
        guard case .computer(let computerID) = place, target.memoryKey != self.target?.memoryKey else { return }
        self.target = target
        problem = nil
        gone = []
        restore(computers.services.newChatMemory.settings(computerID: computerID, key: target.memoryKey))
    }

    func choose(model id: String) {
        guard canChange, var wanted = settings, let report, let model = report.model(id),
            report.block(of: model) == nil
        else { return }
        // An account belongs to one CLI. The list can miss the model before.
        if report.model(wanted.model)?.payer != model.payer,
            !report.accounts(of: model).contains(where: { $0.id == wanted.accountID })
        {
            wanted.accountID = nil
        }
        wanted.model = id
        problem = nil
        gone.subtract([.model, .account, .effort, .fast, .plan, .mode])
        settle(wanted)
    }

    func choose(account id: String) {
        guard accounts.contains(where: { $0.id == id && $0.pause == nil }) else { return }
        change(.account) { $0.accountID = id }
    }

    /// Nothing is the default of the model.
    func choose(effort: String?) {
        guard effort.map({ model?.efforts.contains($0) == true }) ?? true else { return }
        change(.effort) { $0.effort = effort }
    }

    func set(fast isOn: Bool) {
        guard !isOn || model?.hasFastAnswers == true else { return }
        change(.fast) { $0.isFast = isOn }
    }

    func set(planning isOn: Bool) {
        guard !isOn || model?.hasPlanMode == true else { return }
        change(.plan) { $0.isPlanning = isOn }
    }

    func choose(mode: ComputerChatMode) {
        guard modes.contains(mode), !isAboveLimit(mode) else { return }
        change(.mode) { $0.mode = mode }
    }

    private func change(_ part: ComputerNewChatPart, _ edit: (inout ComputerNewChatSettings) -> Void) {
        guard canChange, var settings else { return }
        edit(&settings)
        self.settings = settings
        problem = nil
        gone.remove(part)
    }

    /// The chosen model.
    var model: ComputerNewChatReport.Model? { report?.model(settings?.model) }

    /// The accounts of the chosen model. A paused one is here too, in gray.
    var accounts: [ComputerNewChatReport.Account] { report?.accounts(of: model) ?? [] }

    /// The modes of the chosen model. A mode above the limit is here too, in gray.
    var modes: [ComputerChatMode] { (model?.modes ?? ComputerChatMode.allCases).sorted() }

    func isAboveLimit(_ mode: ComputerChatMode) -> Bool { mode > (report?.highestMode ?? .supervised) }

    // MARK: - Start

    /// The connection text to show.
    var failure: RelayFailure? {
        switch connection {
        case .waiting(let failure), .stopped(let failure): failure
        case .connecting, .connected: loadFailure
        }
    }

    /// Why the person cannot start a chat on the computer now.
    var obstacle: ComputerNewChatObstacle? {
        if access != .open { return .locked }
        if sending == .no, case .computer(let id) = place, let start = lost[id]?.last,
            !unsure.contains(start.request.clientTurnID)
        {
            return .startUnknown
        }
        if connection != .connected { return .notConnected }
        guard let report, loadFailure == nil else { return .notLoaded }
        if !hasConsent { return .noConsent }
        guard let target, let settings else { return report.hasNoPlace ? .noFolders : .missing(.folder) }
        if case .repository(_, branch: nil) = target { return .missing(.branch) }
        if report.isUnsure(of: settings) { return .modelsIncomplete }
        guard let model else { return .missing(.model) }
        if settings.accountID == nil, !report.accounts(of: model).isEmpty { return .missing(.account) }
        if settings.mode == nil { return .missing(.mode) }
        return trimmedText.isEmpty ? .noText : nil
    }

    /// The missing model can be in the complete list.
    var canCheckModels: Bool {
        obstacle == .modelsIncomplete || obstacle == .missing(.model) && report?.hasAllModels == false
    }

    var canSend: Bool { place != .cloud && canChange && obstacle == nil }

    private var trimmedText: String { text.trimmingCharacters(in: .whitespacesAndNewlines) }

    /// Asks the person, then starts the chat one time. A cloud chat has its own way.
    func send() async {
        guard canSend, var start = makeStart() else { return }
        let visit = visit
        problem = nil
        if start.canHaveOtherChoices {
            guard let next = await askBefore(start) else { return }
            start = next
        }
        sending = .working
        do {
            let unlock = computers.services.unlock
            if start.request.mode == .supervised {
                try await unlock.unlock(start.computerID)
            } else {
                try await unlock.askAgain(start.computerID)
            }
        } catch {
            guard visit == self.visit else { return }
            sending = .no
            problem = error as? UnlockFailure == .noPasscode ? .noPasscode : .notConfirmed
            return
        }
        guard visit == self.visit else { return }
        // The choices can change while the person looks at the question.
        guard obstacle == nil, makeStart() == start, let link else {
            sending = .no
            problem = .changed
            return
        }
        lost[start.computerID] = (lost[start.computerID] ?? []).suffix(Self.maxLost - 1) + [start]
        do {
            let chatID = try await link.start(start.request)
            guard visit == self.visit else { return }
            finish(start, chatID: chatID)
        } catch {
            // Also after the end of the sheet, a sure "no" needs no question later.
            // It says nothing about an earlier start, also not about one with the same id.
            if !Self.isLostAnswer(error), var starts = lost[start.computerID],
                let index = starts.lastIndex(of: start)
            {
                starts.remove(at: index)
                keep(starts, on: start.computerID)
            }
            guard visit == self.visit else { return }
            await explain(error, of: start)
        }
    }

    /// The person changed the choices after a start with no known result. The answer to a start does not say
    /// if the chat is an earlier one, so the phone asks for that first.
    ///
    /// Gives the start to send now, or nothing when this one must not go.
    private func askBefore(_ start: Start) async -> Start? {
        guard let link, let earlier = lost[start.computerID]?.last(where: { $0.hasID(of: start) }) else { return nil }
        let visit = visit
        sending = .asking
        let result = try? await link.result(of: earlier.request.clientTurnID)
        guard visit == self.visit else { return nil }
        switch result {
        case .started(let chatID):
            finish(earlier, chatID: chatID, hasOtherChoices: true)
            return nil
        case .notStarted, .refused:
            removeLost(earlier)
            // No chat can start from a refused id any more.
            turnIDs[start.computerID] = result == .notStarted ? earlier.request.clientTurnID : nil
        case .unknown: break
        case nil:
            sending = .no
            problem = .startUnknown
            return nil
        }
        // The choices can change during the question.
        guard obstacle == nil, trimmedText == start.request.text, !hasOtherChoices(than: start), let next = makeStart()
        else {
            sending = .no
            problem = .changed
            return nil
        }
        return next
    }

    /// Asks the computer what became of a start with a lost answer. It sends no start.
    func askAgain() async {
        guard sending == .unknown || sending == .no, case .computer(let id) = place, let start = lost[id]?.last
        else { return }
        let visit = visit
        sending = .asking
        var result: ComputerNewChatResult?
        var before: Int
        repeat {
            before = connects
            result = try? await link?.result(of: start.request.clientTurnID)
            guard visit == self.visit else { return }
            // A new connection can open while the old question still waits.
        } while result == nil && before != connects && connection == .connected
        switch result {
        case .started(let chatID): finish(start, chatID: chatID, hasOtherChoices: hasOtherChoices(than: start))
        case .notStarted:
            removeLost(start)
            turnIDs[id] = start.request.clientTurnID
            sending = .no
            problem = .notStarted
        case .refused(let code):
            removeLost(start)
            await refused(start, code: code)
        case .unknown where turnIDs[id] != start.request.clientTurnID:
            // It is from an earlier sheet. Without a way on, no chat could start here until the app ends.
            unsure.insert(start.request.clientTurnID)
            sending = .no
            problem = .startUnknown
        case .unknown, nil:
            // The start of an earlier sheet can end with a sure "no" during the question.
            sending = lost[id]?.contains { $0.hasID(of: start) } == true ? .unknown : .no
            if case .stopped = connection { giveUpAsking() }
        }
    }

    /// The result of this id is known now. The starts of other texts still have none.
    private func removeLost(_ start: Start) {
        keep(lost[start.computerID, default: []].filter { !$0.hasID(of: start) }, on: start.computerID)
    }

    private func keep(_ starts: [Start], on computerID: String) {
        lost[computerID] = starts.isEmpty ? nil : starts
        // The person read about it before another one could go.
        if let start = starts.last { unsure.insert(start.request.clientTurnID) }
    }

    /// The computer can have the start.
    private static func isLostAnswer(_ error: any Error) -> Bool {
        switch error as? RelayFailure {
        case .answerLost, .badEvent, .eventExpired, .sessionEnded, nil: true
        case .some: false
        }
    }

    private func explain(_ error: any Error, of start: Start) async {
        switch error as? RelayFailure {
        case _ where Self.isLostAnswer(error), nil:
            sending = .unknown
            await askAgain()
        case .noConsent:
            sending = .no
            hasConsent = false
        case .refused(let code, let reason):
            await refused(start, code: reason.isEmpty ? code : reason)
        case .some(let failure):
            sending = .no
            problem = .failed(failure)
        }
    }

    private func refused(_ start: Start, code: String) async {
        sending = .no
        // No chat can start from this id any more.
        turnIDs[start.computerID] = nil
        problem = ComputerNewChatProblem(code: code)
        // The report shows what is gone.
        await load()
    }

    /// Opens the chat of a start. A chat that can have other choices than the sheet does not open by itself.
    private func finish(_ start: Start, chatID: String, hasOtherChoices: Bool = false) {
        removeLost(start)
        turnIDs[start.computerID] = nil
        sending = .no
        guard isPaired else {
            // This phone cannot open the chat any more.
            problem = .startUnknown
            return
        }
        if !start.canHaveOtherChoices {
            computers.services.newChatMemory.save(
                start.settings, computerID: start.computerID, key: start.target.memoryKey)
        }
        guard trimmedText == start.request.text else {
            // The person wrote another text while nobody knew the result.
            problem = .startedBefore
            return
        }
        if start.canHaveOtherChoices {
            problem = .startedUnsure(chatID: chatID, text: start.request.text)
        } else if hasOtherChoices {
            problem = .startedEarlier(chatID: chatID, text: start.request.text)
        } else {
            text = ""
            started = Started(computerID: start.computerID, chatID: chatID)
        }
    }

    /// Opens the chat that did not open by itself. A text that the person wrote after it stays in the draft.
    func openEarlierChat() {
        guard canChange, isPaired, case .computer(let computerID) = place, let chat = problem?.earlierChat
        else { return }
        if trimmedText == chat.text { text = "" }
        started = Started(computerID: computerID, chatID: chat.id)
    }

    /// The person or the computer changed the choices after a start. A sheet with no folder yet has none.
    private func hasOtherChoices(than start: Start) -> Bool {
        guard let target, let settings else { return false }
        return target != start.target || settings != start.settings || model.map { $0.payer != start.payer } ?? false
    }

    /// No answer can come on this connection. The person can go to another place, and the next
    /// connection to this computer asks again.
    private func giveUpAsking() {
        if sending == .unknown { sending = .no }
    }

    /// A start as the person saw it.
    struct Start: Equatable {
        let computerID: String
        let request: ComputerNewChatRequest
        let payer: ComputerNewChatReport.Payer
        let settings: ComputerNewChatSettings
        let target: ComputerNewChatTarget
        /// An earlier start with this id had other choices, and nobody knows if it made the chat.
        let canHaveOtherChoices: Bool

        func hasID(of other: Start) -> Bool { request.clientTurnID == other.request.clientTurnID }
    }

    private func makeStart() -> Start? {
        guard case .computer(let computerID) = place, let target, let settings, let model, let mode = settings.mode
        else { return nil }
        let place: ComputerNewChatRequest.Target
        switch target {
        case .folder(let id): place = .folder(id)
        case .repository(let id, let branch?): place = .repository(id, branch: branch)
        case .repository(_, nil): return nil
        }
        let turnID: String
        var canHaveOtherChoices = false
        if let earlier = lost[computerID]?.last(where: { $0.request.text == trimmedText }) {
            // The computer makes one chat of an id. So the same text again gives the earlier chat, if there is one.
            turnID = earlier.request.clientTurnID
            canHaveOtherChoices = earlier.canHaveOtherChoices || hasOtherChoices(than: earlier)
        } else {
            turnID = turnIDs[computerID] ?? UUID().uuidString.lowercased()
            turnIDs[computerID] = turnID
        }
        return Start(
            computerID: computerID,
            request: ComputerNewChatRequest(
                clientTurnID: turnID, text: trimmedText, target: place, model: model.id,
                accountID: settings.accountID, effort: settings.effort, isFast: settings.isFast,
                isPlanning: settings.isPlanning, mode: mode, language: language, timeZone: timeZone),
            payer: model.payer, settings: settings, target: target, canHaveOtherChoices: canHaveOtherChoices)
    }
}
