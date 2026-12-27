import Foundation
import Observation
import SkynetCore

/// One terminal of the computer on the screen of the phone.
///
/// Input goes out one part at a time, in order, and never two times. Input that cannot go out now
/// is dropped: a command that arrives minutes later can do harm.
@MainActor
@Observable
final class ComputerTerminal: Identifiable {
    enum Target: Equatable {
        case folder(ComputerPolicy.Folder)
        case running(ComputerTerminalInfo)
    }

    enum State: Equatable {
        case closed
        case connecting
        case running
        /// The screen keeps the old output.
        case reconnecting
        case failed(ComputerTerminalProblem)
        case ended(ComputerTerminalEnd)
    }

    /// Why the person must use Face ID again.
    enum Lock: CaseIterable, Equatable {
        case phoneLocked
        /// 5 minutes with no input.
        case noInput
    }

    static let maxInputBytes = 16 * 1024
    static let maxTimeWithoutInput = Duration.seconds(5 * 60)
    static let fontSizes = 8.0...32.0

    let target: Target
    @ObservationIgnored let screen: any ComputerTerminalScreen

    private(set) var state = State.closed
    private(set) var lock: Lock?
    /// A message about the last action. It stays until the person closes it or types again.
    private(set) var notice: ComputerTerminalProblem?
    private(set) var isOutputSkipped = false
    /// Control is on for the next key only.
    private(set) var isControlOn = false
    private(set) var pasteQuestion: ComputerTerminalPaste?
    /// The person tapped this link and did not open it yet.
    private(set) var linkQuestion: URL?
    private(set) var isOpening = false
    private(set) var isEnding = false
    private(set) var fontSize = 13.0

    @ObservationIgnored private let commands: any ComputerTerminalCommanding
    @ObservationIgnored private let confirming: any ComputerTerminalConfirming
    @ObservationIgnored private let now: () -> ContinuousClock.Instant

    @ObservationIgnored private(set) var info: ComputerTerminalInfo?
    /// It changes when the phone locks and when the person leaves. An earlier Face ID then counts no more.
    @ObservationIgnored private var visit = 0
    @ObservationIgnored private var hasLeft = false
    @ObservationIgnored private var endsAfterStart = false

    @ObservationIgnored private var reader: Task<Void, Never>?
    @ObservationIgnored private var readerNumber = 0
    @ObservationIgnored private var position: Int?
    /// The start of a character that the end of the last output cut.
    @ObservationIgnored private var cutCharacter: [UInt8] = []
    /// The reloads since the last output that fits.
    @ObservationIgnored private var reloads = 0

    private enum Showing { case newOutput, oldOutput }
    /// The library answers questions of a program while it shows output.
    @ObservationIgnored private var showing: Showing?

    @ObservationIgnored private var input: [UInt8] = []
    /// It changes when input is dropped. The result of an earlier call then counts no more.
    @ObservationIgnored private var inputNumber = 0
    @ObservationIgnored private var isSending = false
    @ObservationIgnored private var lastInput: ContinuousClock.Instant

    @ObservationIgnored private var size = ComputerTerminalSize(columns: 80, rows: 24)
    /// The size that the computer has. `nil` when it is not known.
    @ObservationIgnored private var sentSize: ComputerTerminalSize?
    @ObservationIgnored private var isResizing = false
    /// The number of times that the terminal opened or connected again.
    @ObservationIgnored private var connections = 0

    init(
        target: Target, screen: any ComputerTerminalScreen, commands: any ComputerTerminalCommanding,
        confirming: any ComputerTerminalConfirming, now: @escaping () -> ContinuousClock.Instant = { .now }
    ) {
        self.target = target
        self.screen = screen
        self.commands = commands
        self.confirming = confirming
        self.now = now
        lastInput = now()
        if case .running(let info) = target { self.info = info }
        screen.terminal = self
    }

    deinit { reader?.cancel() }

    var folderName: String {
        switch target {
        case .folder(let folder): folder.name
        case .running(let info): info.folderName
        }
    }

    var isEnded: Bool { if case .ended = state { true } else { false } }

    var canType: Bool { state == .running && lock == nil && !isEnding }

    /// False when a new try could start a second terminal. The list then shows if the first one runs.
    var canOpen: Bool { !isOpening && !isEnded && !(info == nil && state == .failed(.answerLost)) }

    // MARK: - Open and lock

    /// Asks with Face ID each time. Use it at the start, after a lock and after a failure.
    func open() async {
        guard canOpen, !hasLeft else { return }
        isOpening = true
        defer { isOpening = false }
        let visit = visit
        if reader == nil { state = .connecting }
        do {
            try await confirming.confirm(.open)
        } catch {
            guard visit == self.visit else { return stopOpening() }
            return openFailed(ComputerTerminalProblem(error))
        }
        guard visit == self.visit else { return stopOpening() }

        let size = size
        let opened: ComputerTerminalInfo
        do {
            if let info {
                try await commands.open(info.id, size: size)
                opened = info
            } else if case .folder(let folder) = target {
                opened = try await commands.start(in: folder.id, size: size)
            } else {
                return
            }
        } catch {
            return openFailed(ComputerTerminalProblem(error))
        }
        info = opened
        if endsAfterStart { try? await commands.end(opened.id) }
        guard !hasLeft, !isEnded else { return }
        sentSize = size
        connections += 1
        if reader == nil {
            state = .running
            read(opened.id, after: position)
        }
        // The phone can lock while the computer answers.
        if visit == self.visit {
            lock = nil
            lastInput = now()
        }
        sendSize()
    }

    /// Nothing went to the computer.
    private func stopOpening() {
        if state == .connecting { state = .closed }
    }

    private func openFailed(_ problem: ComputerTerminalProblem) {
        guard !hasLeft, !isEnded else { return }
        switch problem {
        case .gone: finish(.other)
        case .notAllowed: finish(.switchedOff)
        default:
            if reader == nil { state = .failed(problem) } else { notice = problem }
        }
    }

    /// Call it when the phone locks.
    func phoneLocked() {
        visit += 1
        dropInput()
        pasteQuestion = nil
        linkQuestion = nil
        isControlOn = false
        // No Face ID comes before an ended terminal, so its output goes away.
        if isEnded { screen.reset() } else { lock = .phoneLocked }
    }

    private func lockWithoutInput() {
        dropInput()
        notice = .inputRefused
        lock = .noInput
        Task {
            // The phone can lock before this runs.
            if lock == .noInput { await open() }
        }
    }

    // MARK: - Close

    /// Leaves the terminal. It runs on the computer until 30 minutes pass with no input.
    func keepRunning() {
        hasLeft = true
        stop()
        if !isEnded { state = .closed }
    }

    func end() async {
        guard !isEnded, !isEnding else { return }
        guard let info else {
            endsAfterStart = isOpening
            return finish(.endedOnPhone)
        }
        isEnding = true
        defer { isEnding = false }
        dropInput()
        let visit = visit
        do {
            try await confirming.confirm(.end)
            guard visit == self.visit, !isEnded else { return }
            try await commands.end(info.id)
            finish(.endedOnPhone)
        } catch {
            guard !isEnded, !hasLeft else { return }
            let problem = ComputerTerminalProblem(error)
            if problem == .gone { finish(.other) } else { notice = problem }
        }
    }

    /// The computer does not allow a terminal now, so the phone keeps no output.
    func notAllowed() {
        finish(.switchedOff)
        screen.reset()
    }

    private func finish(_ reason: ComputerTerminalEnd) {
        guard !isEnded, !hasLeft else { return }
        stop()
        if lock == .phoneLocked { screen.reset() }
        lock = nil
        state = .ended(reason)
    }

    private func stop() {
        visit += 1
        reader?.cancel()
        reader = nil
        readerNumber += 1
        dropInput()
        isControlOn = false
        pasteQuestion = nil
        linkQuestion = nil
    }

    // MARK: - Output

    private func read(_ id: String, after position: Int?) {
        reader?.cancel()
        readerNumber += 1
        let number = readerNumber
        reader = Task { [weak self, commands] in
            var problem = ComputerTerminalProblem.answerLost
            do {
                for try await event in await commands.events(of: id, after: position) {
                    guard let self, number == self.readerNumber else { return }
                    self.handle(event, id)
                }
            } catch {
                problem = ComputerTerminalProblem(error)
            }
            guard let self, number == self.readerNumber else { return }
            self.readFailed(problem)
        }
    }

    private func handle(_ event: ComputerTerminalEvent, _ id: String) {
        switch event {
        case .output(let output):
            // The computer can repeat output after a reconnect.
            if let position, output.end <= position { return }
            guard output.start == position else {
                if reloads > 0 { return readFailed(.badOutput) }
                reloads += 1
                return read(id, after: nil)
            }
            reloads = 0
            position = output.end
            show(output.bytes, .newOutput)
        case .reload(let output):
            if let position, output.start > position { isOutputSkipped = true }
            position = output.end
            cutCharacter = []
            screen.reset()
            show(output.bytes, .oldOutput)
        case .skipped(let next):
            if let position, next <= position { return }
            isOutputSkipped = true
            position = next
            cutCharacter = []
            // "String terminator" ends each sequence that the gap cut. The library does not take CAN for all of them.
            show([0x1B, 0x5C], .oldOutput)
        case .reconnecting:
            state = .reconnecting
            loseInput()
        case .connected:
            state = .running
            connections += 1
            sendSize()
        case .ended(let reason):
            finish(reason)
        }
    }

    private func readFailed(_ problem: ComputerTerminalProblem) {
        reader?.cancel()
        reader = nil
        readerNumber += 1
        dropInput()
        openFailed(problem)
    }

    /// The library shows a character wrong when other output follows its first half, so it gets whole characters.
    private func show(_ bytes: [UInt8], _ kind: Showing) {
        var whole = cutCharacter + bytes
        cutCharacter = Array(whole.suffix(Self.cutLength(whole)))
        whole.removeLast(cutCharacter.count)
        showing = kind
        screen.show(whole)
        showing = nil
    }

    /// The number of bytes at the end that are the start of a longer character.
    private static func cutLength(_ bytes: [UInt8]) -> Int {
        for (index, byte) in bytes.reversed().prefix(3).enumerated() where byte & 0xC0 != 0x80 {
            let length = byte >= 0xF0 ? 4 : byte >= 0xE0 ? 3 : byte >= 0xC0 ? 2 : 1
            return length > index + 1 ? index + 1 : 0
        }
        return 0
    }

    func hideSkipped() { isOutputSkipped = false }
    func hideNotice() { notice = nil }

    // MARK: - Input

    /// Takes a key of the keyboard.
    func typed(_ bytes: [UInt8]) {
        let isWithControl = isControlOn
        isControlOn = false
        type(isWithControl ? ComputerTerminalKey.withControl(bytes) : bytes)
    }

    /// Takes what the library makes itself: answers to a program, focus reports, and taps for a program.
    /// None of them is the key that Control waits for.
    func reported(_ bytes: [UInt8]) {
        let isFocus = bytes == Array("\u{1B}[I".utf8) || bytes == Array("\u{1B}[O".utf8)
        // Only a tap comes from the person.
        if showing == nil, !isFocus { return type(bytes) }
        // The program got the answers to old output before.
        guard showing != .oldOutput, canType, !isTooLongWithoutInput else { return }
        send(bytes)
    }

    func press(_ key: ComputerTerminalKey) {
        guard canType else { return }
        if key == .control { return isControlOn.toggle() }
        let isWithControl = isControlOn
        isControlOn = false
        type(key.bytes(isControlOn: isWithControl, usesApplicationCursor: screen.usesApplicationCursor))
    }

    func paste(_ text: String) {
        guard canType else { return }
        isControlOn = false
        let paste = ComputerTerminalPaste(text)
        if paste.needsQuestion { pasteQuestion = paste } else { send(paste) }
    }

    func confirmPaste() {
        guard let paste = pasteQuestion else { return }
        pasteQuestion = nil
        if canType { send(paste) } else { notice = .notSent }
    }

    func cancelPaste() { pasteQuestion = nil }

    private func send(_ paste: ComputerTerminalPaste) { type(paste.bytes(isBracketed: screen.usesBracketedPaste)) }

    private var isTooLongWithoutInput: Bool { now() - lastInput >= Self.maxTimeWithoutInput }

    private func type(_ bytes: [UInt8]) {
        guard canType, !bytes.isEmpty else { return }
        if isTooLongWithoutInput { return lockWithoutInput() }
        lastInput = now()
        notice = nil
        send(bytes)
    }

    private func send(_ bytes: [UInt8]) {
        input += bytes
        guard !isSending, let info else { return }
        isSending = true
        Task { await sendInput(to: info.id) }
    }

    /// A new part waits for the end of the last call, also when its input counts no more.
    private func sendInput(to id: String) async {
        while !input.isEmpty {
            let number = inputNumber
            let part = nextPart()
            do {
                try await commands.send(part, to: id)
            } catch {
                // The person can lock, leave or reconnect while the answer is on its way.
                if number == inputNumber { inputFailed(ComputerTerminalProblem(error)) }
            }
        }
        isSending = false
    }

    private func nextPart() -> [UInt8] {
        var count = min(input.count, Self.maxInputBytes)
        if count < input.count {
            // Do not cut a character. Input that is not text has at most three such bytes to step over.
            while count > Self.maxInputBytes - 3, input[count] & 0xC0 == 0x80 { count -= 1 }
        }
        let part = Array(input.prefix(count))
        input.removeFirst(count)
        return part
    }

    private func inputFailed(_ problem: ComputerTerminalProblem) {
        dropInput()
        switch problem {
        case .inputRefused: lockWithoutInput()
        case .gone: finish(.other)
        case .notAllowed: notAllowed()
        default: notice = problem
        }
    }

    private func dropInput() {
        input = []
        inputNumber += 1
    }

    private func loseInput() {
        if isSending { notice = .answerLost }
        dropInput()
    }

    // MARK: - Size

    func sizeChanged(_ size: ComputerTerminalSize) {
        guard size.columns > 1, size.rows > 0 else { return }
        self.size = size
        sendSize()
    }

    /// Sends only the newest size, and one at a time.
    private func sendSize() {
        guard !isResizing, state == .running, lock == nil, let info, size != sentSize else { return }
        isResizing = true
        let size = size
        let connection = connections
        Task {
            var isSent = false
            do {
                try await commands.resize(info.id, to: size)
                isSent = true
            } catch {
                if ComputerTerminalProblem(error) == .gone { finish(.other) }
            }
            isResizing = false
            sentSize = isSent ? size : nil
            // After an error the next connection or the next size sends it again. That connection can be here already.
            if isSent || connection != connections { sendSize() }
        }
    }

    func zoom(by scale: Double) {
        guard scale.isFinite, scale > 0 else { return }
        fontSize = min(max(fontSize * scale, Self.fontSizes.lowerBound), Self.fontSizes.upperBound)
    }

    // MARK: - What a program asks for

    /// Nothing goes to the clipboard. The person can select the text and copy it.
    func programTriedToCopy() {
        if showing != .oldOutput { notice = .copyRefused }
    }

    /// Call it only for a tap on a link. The person then sees the real address and opens it with a second tap.
    func tappedLink(_ text: String) {
        guard lock == nil else { return }
        guard let url = URL(string: text), ["http", "https"].contains(url.scheme?.lowercased()),
            url.host()?.isEmpty == false, url.user() == nil
        else { return notice = .linkRefused }
        linkQuestion = url
    }

    func closeLink() { linkQuestion = nil }
}
