import Foundation
import SkynetCore
import Testing

@testable import Skynet

@MainActor
@Suite struct ComputerTerminalTests {
    private let computer = FakeTerminalComputer()
    private let confirming = FakeTerminalConfirming()
    private let screen = FakeTerminalScreen()
    private let time = FakeTerminalTime()
    private let terminal: ComputerTerminal

    init() {
        terminal = ComputerTerminal(
            target: .folder(.init(id: "folder-1", name: "app")), screen: screen, commands: computer,
            confirming: confirming, now: { [time] in time.now })
    }

    /// Opens the terminal and shows a prompt. The position is then 2.
    private func open() async {
        await terminal.open()
        await waitUntil { computer.reads.count == 1 }
        computer.reload("$ ")
        await waitUntil { screen.text == "$ " }
    }

    private func type(_ text: String) { terminal.typed(Array(text.utf8)) }

    private func isSend(_ command: FakeTerminalComputer.Command) -> Bool { if case .send = command { true } else { false } }
    private func isResize(_ command: FakeTerminalComputer.Command) -> Bool {
        if case .resize = command { true } else { false }
    }
    private func isStart(_ command: FakeTerminalComputer.Command) -> Bool { if case .start = command { true } else { false } }
    private func isOpen(_ command: FakeTerminalComputer.Command) -> Bool { if case .open = command { true } else { false } }
    private func isEnd(_ command: FakeTerminalComputer.Command) -> Bool { if case .end = command { true } else { false } }

    // MARK: - Open

    @Test func opensWithFaceIDAndTheSizeOfTheView() async {
        terminal.sizeChanged(.init(columns: 48, rows: 20))
        #expect(terminal.state == .closed && computer.commands.isEmpty)
        await open()
        #expect(confirming.asked == [.open] && terminal.state == .running && terminal.canType)
        #expect(computer.commands == [.start(folder: "folder-1", .init(columns: 48, rows: 20))])
        #expect(computer.reads == [nil])
    }

    @Test func showsConnectingWhileTheComputerAnswers() async {
        computer.holds = isStart
        let opening = Task { await terminal.open() }
        await waitUntil { !computer.heldCommands.isEmpty }
        #expect(terminal.state == .connecting && !terminal.canType && !terminal.canOpen)
        type("a")
        computer.answer()
        await opening.value
        #expect(terminal.state == .running && computer.sent.isEmpty)
    }

    @Test(arguments: [UnlockFailure.cancelled, .noPasscode])
    func noFaceIDSendsNothing(failure: UnlockFailure) async {
        confirming.error = failure
        await terminal.open()
        #expect(computer.commands.isEmpty)
        #expect(terminal.state == .failed(failure == .noPasscode ? .noPasscode : .notConfirmed) && terminal.canOpen)
    }

    @Test func aSecondOpenAtTheSameTimeDoesNothing() async {
        computer.holds = isStart
        let opening = Task { await terminal.open() }
        await waitUntil { !computer.heldCommands.isEmpty }
        await terminal.open()
        computer.answer()
        await opening.value
        #expect(computer.commands.count == 1 && confirming.asked.count == 1)
    }

    @Test func aLostAnswerToAStartDoesNotStartASecondTerminal() async {
        computer.fail(ComputerTerminalError.answerLost, isStart)
        await terminal.open()
        #expect(terminal.state == .failed(.answerLost) && !terminal.canOpen)
        await terminal.open()
        #expect(computer.commands.count == 1)
    }

    @Test(arguments: [
        (ComputerTerminalError.Refusal.tooMany, ComputerTerminal.State.failed(.tooMany)), (.other, .failed(.other)),
        (.notAllowed, .ended(.switchedOff)), (.gone, .ended(.other)),
    ])
    func showsARefusedOpen(refusal: ComputerTerminalError.Refusal, state: ComputerTerminal.State) async {
        computer.fail(ComputerTerminalError.refused(refusal), isStart)
        await terminal.open()
        #expect(terminal.state == state)
    }

    // MARK: - Input

    @Test func keysGoOutInOrderAndOnePartAtATime() async {
        await open()
        computer.holds = isSend
        type("a")
        await waitUntil { !computer.heldCommands.isEmpty }
        type("b")
        terminal.press(.escape)
        type("c")
        await settleTasks()
        #expect(computer.sent == [Array("a".utf8)])
        computer.answer()
        await waitUntil { computer.sent.count == 2 }
        #expect(computer.sentText == "ab\u{1B}c")
        computer.answer()
        await settleTasks()
        type("d")
        await waitUntil { computer.sent.count == 3 }
        #expect(computer.sentText == "ab\u{1B}cd")
        computer.answer()
    }

    @Test func longInputGoesOutInPartsOf16KBWithWholeCharacters() async {
        await open()
        let text = "a" + String(repeating: "ש", count: 20_000)
        terminal.paste(text)
        await waitUntil { computer.sent.joined().count == text.utf8.count }
        #expect(computer.sentText == text)
        #expect(computer.sent.count == 3 && computer.sent.allSatisfy { $0.count <= 16 * 1024 })
        #expect(computer.sent.allSatisfy { String(validating: $0, as: UTF8.self) != nil })
    }

    @Test func inputThatIsNotTextStillGoesOut() async {
        await open()
        let bytes = [UInt8](repeating: 0x80, count: 40_000)
        terminal.typed(bytes)
        await waitUntil { computer.sent.joined().count == bytes.count }
        #expect(Array(computer.sent.joined()) == bytes && computer.sent.allSatisfy { $0.count <= 16 * 1024 })
    }

    @Test func controlIsOnForOneKey() async {
        await open()
        terminal.press(.control)
        #expect(terminal.isControlOn)
        type("c")
        type("c")
        #expect(!terminal.isControlOn)
        terminal.press(.control)
        terminal.press(.left)
        terminal.press(.left)
        terminal.press(.control)
        terminal.press(.control)
        type("d")
        await waitUntil { computer.sentText.hasSuffix("d") }
        #expect(computer.sentText == "\u{03}c\u{1B}[1;5D\u{1B}[Dd")
    }

    @Test func aFocusReportIsNotAKeyOfThePerson() async {
        await open()
        computer.fail(ComputerTerminalError.answerLost, isSend)
        type("x")
        await waitUntil { terminal.notice == .answerLost }
        terminal.press(.control)
        time.now += .seconds(200)
        terminal.reported(Array("\u{1B}[I".utf8))
        #expect(terminal.isControlOn && terminal.notice == .answerLost)
        time.now += .seconds(200)
        terminal.reported(Array("\u{1B}[O".utf8))
        await settleTasks()
        #expect(terminal.lock == nil && terminal.isControlOn)
        type("c")
        await waitUntil { terminal.lock != nil }
        #expect(terminal.lock == .noInput && computer.sentText == "x\u{1B}[I")
    }

    @Test func aTapInAProgramKeepsControlForTheNextKey() async {
        await open()
        terminal.press(.control)
        terminal.reported(Array("\u{1B}[<0;1;1M".utf8))
        await waitUntil { !computer.sent.isEmpty }
        type("c")
        await waitUntil { computer.sentText.hasSuffix("\u{03}") }
        #expect(computer.sentText == "\u{1B}[<0;1;1M\u{03}")
    }

    @Test func arrowsUseTheModeOfTheProgram() async {
        await open()
        screen.usesApplicationCursor = true
        terminal.press(.up)
        await waitUntil { !computer.sent.isEmpty }
        #expect(computer.sentText == "\u{1B}OA")
    }

    @Test func aLostAnswerDropsTheRestAndSaysSo() async {
        await open()
        computer.holds = isSend
        type("rm ")
        await waitUntil { !computer.heldCommands.isEmpty }
        type("-rf")
        computer.answer(ComputerTerminalError.answerLost)
        await waitUntil { terminal.notice != nil }
        await settleTasks()
        #expect(terminal.notice == .answerLost && computer.sentText == "rm ")
        computer.holds = { _ in false }
        type("x")
        await waitUntil { computer.sent.count == 2 }
        #expect(computer.sentText == "rm x" && terminal.notice == nil)
    }

    @Test(arguments: [
        (ComputerTerminalError.Refusal.gone, ComputerTerminalEnd.other), (.notAllowed, .switchedOff),
    ])
    func refusedInputCanEndTheTerminal(refusal: ComputerTerminalError.Refusal, reason: ComputerTerminalEnd) async {
        await open()
        computer.fail(ComputerTerminalError.refused(refusal), isSend)
        type("a")
        await waitUntil { terminal.isEnded }
        #expect(terminal.state == .ended(reason))
    }

    // MARK: - Paste

    @Test func oneLinePastesAtOnce() async {
        await open()
        terminal.press(.control)
        terminal.paste("ls")
        await waitUntil { !computer.sent.isEmpty }
        #expect(computer.sentText == "ls" && terminal.pasteQuestion == nil && !terminal.isControlOn)
    }

    @Test func moreThanOneLineAsksFirst() async {
        await open()
        terminal.paste("ls\nrm a\u{200B}")
        await settleTasks()
        #expect(computer.sent.isEmpty && terminal.pasteQuestion?.shownText.contains("⟨U+200B⟩") == true)
        terminal.cancelPaste()
        #expect(terminal.pasteQuestion == nil)
        terminal.confirmPaste()
        await settleTasks()
        #expect(computer.sent.isEmpty)

        terminal.paste("ls\npwd")
        // The program can change the mode while the question is open.
        screen.usesBracketedPaste = true
        terminal.confirmPaste()
        await waitUntil { !computer.sent.isEmpty }
        #expect(computer.sentText == "\u{1B}[200~ls\rpwd\u{1B}[201~" && terminal.pasteQuestion == nil)
    }

    @Test func aPasteThatWaitsDoesNotGoOutAfterTheConnectionIsLost() async {
        await open()
        terminal.paste("ls\npwd")
        computer.emit(.reconnecting)
        await waitUntil { terminal.state == .reconnecting }
        terminal.confirmPaste()
        await settleTasks()
        #expect(computer.sent.isEmpty && terminal.notice == .notSent)
    }

    // MARK: - A paste that is cut

    private static let pasteEnd = "\u{1B}[201~"
    /// What goes out when the start or the end can have arrived. It does nothing in a program with no open paste.
    private nonisolated static let emptyPaste = "\u{1B}[200~\u{1B}[201~"

    /// Pastes more than two parts. The first part is then on its way.
    private func startLongPaste() async {
        await open()
        screen.usesBracketedPaste = true
        computer.holds = isSend
        terminal.paste(String(repeating: "a", count: 40_000))
        await waitUntil { !computer.heldCommands.isEmpty }
    }

    @Test(arguments: [ComputerTerminalError.refused(.tooFast), .answerLost, .notSent])
    func aRefusedPartEndsThePasteWithoutAKeyOfThePerson(error: ComputerTerminalError) async {
        await startLongPaste()
        computer.answer()
        await waitUntil { computer.sent.count == 2 }
        computer.holds = { _ in false }
        terminal.press(.control)
        computer.answer(error)
        await waitUntil { computer.sent.count == 3 }
        await settleTasks()
        #expect(computer.sent.count == 3 && computer.sent.last == Array(Self.pasteEnd.utf8))
        #expect(terminal.isControlOn && terminal.notice != nil)
    }

    @Test func aProgramThatDoesNotReadShowsAndTheTerminalStaysOpen() async {
        await open()
        computer.fail(ComputerTerminalError.refused(.busy), isSend)
        type("a")
        await waitUntil { terminal.notice == .busy }
        #expect(terminal.state == .running && computer.reads == [nil])
    }

    @Test func anotherShellShowsAndGetsNoPartOfTheOldInput() async {
        await startLongPaste()
        computer.answer()
        await waitUntil { computer.sent.count == 2 }
        computer.holds = { _ in false }
        computer.answer(ComputerTerminalError.refused(.otherShell))
        await waitUntil { computer.reads.count == 2 }
        await settleTasks()
        #expect(terminal.notice == .otherShell && computer.reads == [nil, nil])
        #expect(computer.sent.count == 2)
    }

    @Test func aPasteThatDidNotStartNeedsNoEnd() async {
        await startLongPaste()
        computer.holds = { _ in false }
        computer.answer(ComputerTerminalError.refused(.tooFast))
        await settleTasks()
        #expect(computer.sent.count == 1)
    }

    @Test func aLostShortPasteNeedsNoEnd() async {
        await open()
        screen.usesBracketedPaste = true
        computer.fail(ComputerTerminalError.answerLost, isSend)
        terminal.paste("ls")
        await waitUntil { terminal.notice != nil }
        await settleTasks()
        #expect(computer.sent.count == 1)
    }

    @Test func aLostLastPartEndsThePasteAgain() async {
        await startLongPaste()
        computer.answer()
        await waitUntil { computer.sent.count == 2 }
        computer.answer()
        await waitUntil { computer.sent.count == 3 }
        #expect(computer.sentText.hasSuffix(Self.pasteEnd))
        computer.holds = { _ in false }
        computer.answer(ComputerTerminalError.answerLost)
        await waitUntil { computer.sent.count == 4 }
        #expect(computer.sent.last == Array(Self.emptyPaste.utf8))
    }

    @Test func anEndThatIsRefusedWaitsForTheNextInput() async {
        await startLongPaste()
        computer.answer()
        await waitUntil { computer.sent.count == 2 }
        computer.holds = { _ in false }
        computer.fail(ComputerTerminalError.refused(.tooFast)) { $0 == .send(Array(Self.pasteEnd.utf8)) }
        computer.answer(ComputerTerminalError.refused(.tooFast))
        await waitUntil { computer.sent.count == 3 }
        computer.output("x", at: 2)
        await settleTasks()
        #expect(computer.sent.count == 3)
        type("c")
        await waitUntil { computer.sent.count == 5 }
        type("d")
        await waitUntil { computer.sent.count == 6 }
        #expect(computer.sent.suffix(3) == [Array(Self.pasteEnd.utf8), Array("c".utf8), Array("d".utf8)])
    }

    @Test func aReconnectEndsThePasteAfterTheOldCall() async {
        await startLongPaste()
        computer.emit(.reconnecting)
        computer.emit(.connected)
        await waitUntil { terminal.notice == .answerLost && terminal.state == .running }
        await settleTasks()
        #expect(computer.sent.count == 1)
        computer.holds = { _ in false }
        computer.answer(ComputerTerminalError.answerLost)
        await waitUntil { computer.sent.count == 2 }
        #expect(computer.sent.last == Array(Self.emptyPaste.utf8))
    }

    @Test func aLockEndsThePasteAfterFaceID() async {
        await startLongPaste()
        terminal.phoneLocked()
        computer.holds = { _ in false }
        computer.answer()
        await settleTasks()
        #expect(computer.sent.count == 1)
        await terminal.open()
        await waitUntil { computer.sent.count == 2 }
        #expect(computer.sent.last == Array(Self.pasteEnd.utf8))
    }

    @Test func aProgramThatEndedGetsNoEnd() async {
        await startLongPaste()
        computer.emit(.reconnecting)
        await waitUntil { terminal.state == .reconnecting }
        computer.holds = { _ in false }
        computer.answer()
        await settleTasks()
        // Bracketed paste goes off with the program, and the next program turns it on again.
        screen.usesBracketedPaste = false
        computer.output("x", at: 2)
        await waitUntil { screen.text == "$ x" }
        screen.usesBracketedPaste = true
        computer.emit(.connected)
        await waitUntil { terminal.state == .running }
        type("c")
        await waitUntil { computer.sent.count == 2 }
        #expect(computer.sent.last == Array("c".utf8))
    }

    @Test func aPasteWithoutBracketsNeedsNoEnd() async {
        await open()
        computer.holds = isSend
        terminal.paste(String(repeating: "a", count: 40_000))
        await waitUntil { !computer.heldCommands.isEmpty }
        screen.usesBracketedPaste = true
        computer.holds = { _ in false }
        computer.answer(ComputerTerminalError.answerLost)
        await settleTasks()
        #expect(computer.sent.count == 1)
    }

    // MARK: - Ctrl+C

    private static let interrupt: [UInt8] = [0x03]

    @Test func controlCDropsTheInputThatWaitsAndGoesNext() async {
        await open()
        computer.holds = isSend
        terminal.paste(String(repeating: "a", count: 40_000))
        await waitUntil { !computer.heldCommands.isEmpty }
        type("ls\r")
        terminal.press(.control)
        type("c")
        type("pw")
        type("d")
        computer.holds = { _ in false }
        computer.answer()
        await waitUntil { computer.sent.count >= 3 }
        await settleTasks()
        #expect(Array(computer.sent.dropFirst()) == [Self.interrupt, Array("pwd".utf8)])
    }

    @Test func controlCGoesAfterTheEndOfTheCutPaste() async {
        await startLongPaste()
        type("\u{03}")
        type("x")
        #expect(computer.sent.count == 1)
        computer.holds = { _ in false }
        computer.answer()
        await waitUntil { computer.sent.count >= 4 }
        await settleTasks()
        #expect(Array(computer.sent.dropFirst()) == [Array(Self.pasteEnd.utf8), Self.interrupt, Array("x".utf8)])
    }

    /// The part before Ctrl+C is the first of a paste, so a refused one started no paste.
    @Test(arguments: [
        (ComputerTerminalError.answerLost, [ComputerTerminalTests.emptyPaste, "\u{03}"]), (.refused(.busy), ["\u{03}"]),
    ])
    func controlCStillGoesWhenThePartBeforeItFails(error: ComputerTerminalError, after: [String]) async {
        await startLongPaste()
        type("\u{03}")
        computer.holds = { _ in false }
        computer.answer(error)
        await waitUntil { computer.sent.count >= after.count + 1 }
        await settleTasks()
        #expect(Array(computer.sent.dropFirst()) == after.map { Array($0.utf8) })
    }

    @Test func controlCGoesBeforeTheEndOfThePasteWhenTheComputerHasNoSpace() async {
        await startLongPaste()
        type("\u{03}")
        type("x")
        computer.holds = { _ in false }
        computer.fail(ComputerTerminalError.refused(.busy)) { $0 == .send(Array(Self.pasteEnd.utf8)) }
        computer.answer()
        await waitUntil { computer.sent.count >= 5 }
        await settleTasks()
        #expect(
            Array(computer.sent.dropFirst()) == [
                Array(Self.pasteEnd.utf8), Self.interrupt, Array(Self.emptyPaste.utf8), Array("x".utf8),
            ])
        #expect(terminal.notice == nil)
    }

    @Test(arguments: [true, false])
    func aControlCInAPasteDropsNothing(isBracketed: Bool) async {
        await open()
        screen.usesBracketedPaste = isBracketed
        computer.holds = isSend
        type("a")
        await waitUntil { !computer.heldCommands.isEmpty }
        type("b")
        for text in ["\u{03}", "c\u{03}d"] {
            terminal.paste(text)
            terminal.confirmPaste()
        }
        computer.holds = { _ in false }
        computer.answer()
        await waitUntil { computer.sent.count >= 2 }
        await settleTasks()
        #expect(computer.sentText == (isBracketed ? "ab\u{1B}[200~cd\u{1B}[201~" : "abcd"))
    }

    // MARK: - Output

    @Test func showsOutputInOrderAndOnlyOnce() async {
        await open()
        computer.output("one", at: 2)
        computer.output("one", at: 2)
        computer.output("two", at: 5)
        await waitUntil { screen.text.hasSuffix("two") }
        #expect(screen.text == "$ onetwo" && computer.reads.count == 1 && !terminal.isOutputSkipped)
    }

    @Test func aCharacterThatIsCutArrivesWhole() async {
        await open()
        let bytes = Array("ש👩‍👩‍👦".utf8)
        for (index, byte) in bytes.enumerated() {
            computer.emit(.output(.init(start: 2 + index, end: 3 + index, bytes: [byte])))
        }
        await waitUntil { screen.bytes.count == 2 + bytes.count }
        #expect(screen.text == "$ ש👩‍👩‍👦" && screen.parts.allSatisfy { String(validating: $0, as: UTF8.self) != nil })
    }

    @Test func bytesThatAreNotTextStillShow() async {
        await open()
        computer.emit(.output(.init(start: 2, end: 8, bytes: [0x80, 0x80, 0x80, 0x80, 0xFF, 0x41])))
        await waitUntil { screen.bytes.last == 0x41 }
        #expect(screen.bytes.suffix(6) == [0x80, 0x80, 0x80, 0x80, 0xFF, 0x41])
    }

    @Test(arguments: [7, 3])
    func aGapOrAPartialRepeatLoadsTheLastOutputAgain(start: Int) async {
        await open()
        computer.output("abc", at: 2)
        computer.output("xyz", at: start)
        await waitUntil { computer.reads.count == 2 }
        #expect(computer.reads == [nil, nil] && screen.text == "$ abc")
        computer.emit(.output(.init(start: 5, end: 6, bytes: [0x21])), stream: 0)
        computer.reload("$ abcde")
        computer.output("f", at: 7)
        await waitUntil { screen.text.hasSuffix("f") }
        #expect(screen.text == "$ abcdef" && !terminal.isOutputSkipped && screen.resets == 2)
    }

    @Test func aComputerThatNeverFitsStopsTheOutput() async {
        await open()
        computer.output("x", at: 9)
        await waitUntil { computer.reads.count == 2 }
        computer.reload("$ ")
        computer.output("x", at: 9)
        await waitUntil { terminal.state == .failed(.badOutput) }
        #expect(terminal.state == .failed(.badOutput) && computer.reads.count == 2 && terminal.canOpen)
    }

    @Test func aReloadThatStartsLaterSaysThatOutputIsMissing() async {
        await open()
        computer.reload("new", at: 50_000)
        computer.output("er", at: 50_003)
        await waitUntil { screen.text == "newer" }
        #expect(screen.text == "newer" && terminal.isOutputSkipped)
        terminal.hideSkipped()
        #expect(!terminal.isOutputSkipped)
    }

    @Test func skippedOutputShowsItsMarkAndEndsTheCutSequence() async {
        await open()
        computer.emit(.output(.init(start: 2, end: 4, bytes: [0xF0, 0x9F])))
        computer.emit(.skipped(to: 900))
        computer.output("ok", at: 900)
        await waitUntil { screen.text.hasSuffix("ok") }
        #expect(terminal.isOutputSkipped && screen.bytes == Array("$ ".utf8) + [0x1B, 0x5C] + Array("ok".utf8))
        #expect(computer.reads.count == 1)
        terminal.hideSkipped()
        computer.emit(.skipped(to: 900))
        await settleTasks()
        #expect(!terminal.isOutputSkipped)
    }

    @Test func theLibraryAnswersNewOutputOnly() async {
        await terminal.open()
        await waitUntil { computer.reads.count == 1 }
        screen.onShow = { $0?.reported(Array("\u{1B}[1;1R".utf8)) }
        terminal.press(.control)
        computer.reload("$ \u{1B}[6n")
        await waitUntil { screen.resets == 1 }
        await settleTasks()
        #expect(computer.sent.isEmpty)
        computer.output("\u{1B}[6n", at: 6)
        await waitUntil { !computer.sent.isEmpty }
        #expect(computer.sentText == "\u{1B}[1;1R" && terminal.isControlOn)
    }

    // MARK: - Connection

    @Test func aReconnectKeepsTheOldOutputAndTakesNoInput() async {
        await open()
        computer.emit(.reconnecting)
        await waitUntil { terminal.state == .reconnecting }
        #expect(screen.text == "$ " && !terminal.canType && terminal.notice == nil)
        type("a")
        terminal.press(.tab)
        terminal.paste("b")
        computer.emit(.connected)
        computer.output("more", at: 2)
        await waitUntil { screen.text == "$ more" }
        #expect(terminal.state == .running && computer.sent.isEmpty && confirming.asked == [.open])
    }

    @Test func afterADisconnectNewInputWaitsForTheEndOfTheOldCall() async {
        await open()
        computer.holds = isSend
        type("a")
        await waitUntil { !computer.heldCommands.isEmpty }
        type("b")
        computer.emit(.reconnecting)
        computer.emit(.connected)
        await waitUntil { terminal.notice == .answerLost && terminal.state == .running }
        type("c")
        await settleTasks()
        #expect(computer.sentText == "a")
        computer.answer(ComputerTerminalError.refused(.needsOpen))
        await waitUntil { computer.sent.count == 2 }
        #expect(computer.sentText == "ac" && terminal.lock == nil && terminal.notice == nil && terminal.canType)
        computer.answer()
    }

    @Test func aCallThatNeverGetsAnAnswerEndsAtTheDisconnect() async {
        await open()
        computer.holds = { isSend($0) || isResize($0) }
        type("a")
        terminal.sizeChanged(.init(columns: 50, rows: 30))
        await waitUntil { computer.heldCommands.count == 2 }
        terminal.sizeChanged(.init(columns: 60, rows: 30))
        computer.holds = { _ in false }
        computer.emit(.reconnecting)
        computer.emit(.connected)
        await waitUntil { terminal.notice == .answerLost && terminal.state == .running }
        type("c")
        // The answers can come after the new connection.
        computer.answer(ComputerTerminalError.answerLost)
        computer.answer(ComputerTerminalError.answerLost)
        await waitUntil { computer.sentText == "ac" && computer.sizes.count == 2 }
        #expect(computer.sentText == "ac" && computer.sizes.last == .init(columns: 60, rows: 30))
    }

    @Test func afterALockNewInputWaitsForTheEndOfTheOldCall() async {
        await open()
        computer.holds = isSend
        type("a")
        await waitUntil { !computer.heldCommands.isEmpty }
        terminal.phoneLocked()
        await terminal.open()
        type("b")
        await settleTasks()
        #expect(computer.sentText == "a")
        computer.answer()
        await waitUntil { computer.sent.count == 2 }
        #expect(computer.sentText == "ab")
        computer.answer()
    }

    @Test func aLockRightAfterARefusalDoesNotAskForFaceID() async {
        await open()
        time.now += .seconds(300)
        type("a")
        terminal.phoneLocked()
        await settleTasks()
        #expect(confirming.asked == [.open] && terminal.lock == .phoneLocked)
    }

    @Test func aStreamThatStopsCanOpenAgainFromItsPosition() async {
        await open()
        computer.closeStream(ComputerTerminalError.notSent)
        await waitUntil { terminal.state == .failed(.notSent) }
        #expect(screen.text == "$ " && terminal.canOpen)
        await terminal.open()
        await waitUntil { computer.reads.count == 2 }
        #expect(computer.reads == [nil, 2] && terminal.state == .running && confirming.asked == [.open, .open])
        computer.output("more", at: 2)
        await waitUntil { screen.text == "$ more" }
        #expect(screen.text == "$ more")
    }

    @Test(arguments: ComputerTerminalEnd.allCases)
    func showsWhyItEnded(reason: ComputerTerminalEnd) async {
        await open()
        terminal.paste("a\nb")
        computer.emit(.ended(reason))
        await waitUntil { terminal.isEnded }
        let keepsOutput = reason != .switchedOff && reason != .phoneRemoved
        #expect(terminal.state == .ended(reason) && terminal.pasteQuestion == nil)
        #expect(screen.text == (keepsOutput ? "$ " : ""))
        #expect(!terminal.canType && !terminal.canOpen)
        await terminal.open()
        await terminal.end()
        #expect(computer.commands.count == 1 && terminal.state == .ended(reason))
    }

    // MARK: - Size

    @Test func sendsOnlyTheNewestSizeAndNotTheSameTwice() async {
        await open()
        computer.holds = isResize
        terminal.sizeChanged(.init(columns: 80, rows: 24))
        await settleTasks()
        #expect(computer.sizes.isEmpty)
        for columns in 81...90 { terminal.sizeChanged(.init(columns: columns, rows: 24)) }
        terminal.sizeChanged(.init(columns: 0, rows: 0))
        await waitUntil { !computer.heldCommands.isEmpty }
        computer.answer()
        await waitUntil { !computer.heldCommands.isEmpty }
        computer.answer()
        await settleTasks()
        #expect(computer.sizes == [.init(columns: 81, rows: 24), .init(columns: 90, rows: 24)])
    }

    @Test func aSizeThatChangesDuringTheStartGoesOutAfterIt() async {
        computer.holds = isStart
        let opening = Task { await terminal.open() }
        await waitUntil { !computer.heldCommands.isEmpty }
        terminal.sizeChanged(.init(columns: 50, rows: 30))
        computer.answer()
        await opening.value
        await waitUntil { !computer.sizes.isEmpty }
        #expect(computer.sizes == [.init(columns: 50, rows: 30)])
    }

    @Test func aSizeThatDidNotArriveGoesOutAfterTheReconnect() async {
        await open()
        computer.fail(ComputerTerminalError.answerLost, isResize)
        terminal.sizeChanged(.init(columns: 50, rows: 30))
        await waitUntil { !computer.sizes.isEmpty }
        await settleTasks()
        #expect(computer.sizes.count == 1)
        computer.emit(.reconnecting)
        computer.emit(.connected)
        await waitUntil { computer.sizes.count == 2 }
        #expect(computer.sizes.last == .init(columns: 50, rows: 30))
    }

    @Test func pinchStaysInItsLimits() {
        terminal.zoom(by: 1.5)
        #expect(terminal.fontSize == 19.5)
        terminal.zoom(by: 100)
        #expect(terminal.fontSize == 32)
        terminal.zoom(by: 0.001)
        terminal.zoom(by: .nan)
        terminal.zoom(by: 0)
        #expect(terminal.fontSize == 8)
    }

    // MARK: - 5 minutes with no input

    @Test func aRefusalAfter5MinutesAsksForFaceIDAndDropsTheInput() async {
        await open()
        computer.fail(ComputerTerminalError.refused(.needsOpen), isSend)
        computer.holds = isOpen
        type("a")
        await waitUntil { !computer.heldCommands.isEmpty }
        #expect(terminal.lock == .noInput && terminal.notice == .inputRefused && confirming.asked == [.open, .open])
        type("b")
        computer.answer()
        await waitUntil { terminal.lock == nil }
        type("c")
        await waitUntil { computer.sent.count == 2 }
        #expect(computer.sentText == "ac" && computer.reads.count == 1)
    }

    @Test func thePhoneAlsoCounts5MinutesAndAnswersOfTheLibraryDoNotCount() async {
        await open()
        screen.onShow = { $0?.reported([0x1B]) }
        time.now += .seconds(200)
        computer.output("x", at: 2)
        await waitUntil { computer.sent.count == 1 }
        time.now += .seconds(100)
        computer.output("y", at: 3)
        await waitUntil { screen.text == "$ xy" }
        await settleTasks()
        #expect(computer.sent.count == 1 && terminal.lock == nil)

        confirming.error = .cancelled
        type("a")
        await waitUntil { terminal.notice == .notConfirmed }
        #expect(terminal.lock == .noInput && computer.sent.count == 1 && !terminal.canType)

        confirming.error = nil
        await terminal.open()
        type("b")
        await waitUntil { computer.sent.count == 2 }
        #expect(terminal.lock == nil && computer.sent.last == Array("b".utf8))
    }

    // MARK: - Phone lock

    @Test func aLockedPhoneStopsInputUntilFaceID() async {
        await open()
        terminal.press(.control)
        terminal.paste("a\nb")
        terminal.press(.control)
        terminal.tappedLink("https://example.com")
        terminal.phoneLocked()
        #expect(terminal.lock == .phoneLocked && terminal.pasteQuestion == nil && terminal.linkQuestion == nil)
        #expect(!terminal.isControlOn && !terminal.canType)
        type("a")
        terminal.confirmPaste()
        terminal.tappedLink("https://example.com")
        await settleTasks()
        #expect(computer.sent.isEmpty && terminal.linkQuestion == nil)
        await terminal.open()
        #expect(terminal.lock == nil && terminal.canType && computer.commands.last == .open("t1", .init(columns: 80, rows: 24)))
    }

    @Test func aLockDuringFaceIDSendsNothing() async {
        confirming.onConfirm = { [terminal] in terminal.phoneLocked() }
        await terminal.open()
        #expect(computer.commands.isEmpty && terminal.state == .closed && terminal.lock == .phoneLocked)
        confirming.onConfirm = nil
        await terminal.open()
        #expect(terminal.state == .running && terminal.lock == nil)
    }

    @Test func aLockWhileTheComputerAnswersStaysLocked() async {
        computer.holds = isStart
        let opening = Task { await terminal.open() }
        await waitUntil { !computer.heldCommands.isEmpty }
        terminal.phoneLocked()
        computer.answer()
        await opening.value
        #expect(terminal.lock == .phoneLocked && !terminal.canType && terminal.info?.id == "t1")
        await terminal.open()
        #expect(terminal.canType && computer.commands.last == .open("t1", .init(columns: 80, rows: 24)))
    }

    @Test func aLockStopsInputThatWaits() async {
        await open()
        computer.holds = isSend
        type("a")
        await waitUntil { !computer.heldCommands.isEmpty }
        type("b")
        terminal.phoneLocked()
        computer.answer()
        await settleTasks()
        #expect(computer.sentText == "a")
    }

    @Test func aTerminalThatEndsOnALockedPhoneShowsNoOutput() async {
        await open()
        terminal.phoneLocked()
        computer.emit(.ended(.noInput))
        await waitUntil { terminal.isEnded }
        #expect(screen.text.isEmpty && terminal.state == .ended(.noInput))
    }

    @Test func anEndedTerminalLosesItsOutputWhenThePhoneLocks() async {
        await open()
        computer.emit(.ended(.shellExited))
        await waitUntil { terminal.isEnded }
        terminal.phoneLocked()
        #expect(screen.text.isEmpty && terminal.lock == nil)
    }

    // MARK: - Close

    @Test func endAsksForTheKeyAndEndsIt() async {
        await open()
        await terminal.end()
        #expect(confirming.asked == [.open, .end] && computer.commands.last == .end("t1"))
        #expect(terminal.state == .ended(.endedOnPhone))
    }

    @Test func keepRunningSendsNothingAndIgnoresLaterEvents() async {
        await open()
        terminal.keepRunning()
        computer.output("late", at: 2)
        await settleTasks()
        #expect(computer.commands.count == 1 && terminal.state == .closed && screen.text == "$ ")
        await terminal.open()
        #expect(computer.commands.count == 1)
    }

    @Test func anEndWithNoFaceIDOrALostAnswerKeepsTheTerminal() async {
        await open()
        confirming.error = .cancelled
        await terminal.end()
        #expect(terminal.notice == .notConfirmed && computer.commands.count == 1 && terminal.canType)
        confirming.error = nil
        computer.fail(ComputerTerminalError.answerLost, isEnd)
        await terminal.end()
        #expect(terminal.notice == .answerLost && terminal.state == .running)
        computer.emit(.ended(.endedOnPhone))
        await waitUntil { terminal.isEnded }
        #expect(terminal.state == .ended(.endedOnPhone))
    }

    @Test func anEndEventBeforeTheAnswerKeepsItsReason() async {
        await open()
        computer.holds = isEnd
        let ending = Task { await terminal.end() }
        await waitUntil { !computer.heldCommands.isEmpty }
        type("a")
        computer.emit(.ended(.endedOnComputer))
        await waitUntil { terminal.isEnded }
        computer.answer(ComputerTerminalError.refused(.gone))
        await ending.value
        #expect(terminal.state == .ended(.endedOnComputer) && terminal.notice == nil && computer.sent.isEmpty)
    }

    @Test func aLockDuringFaceIDForEndSendsNothing() async {
        await open()
        confirming.onConfirm = { [terminal] in terminal.phoneLocked() }
        await terminal.end()
        #expect(computer.commands.count == 1 && terminal.lock == .phoneLocked)
    }

    @Test func anEndDuringTheStartEndsTheNewTerminal() async {
        computer.holds = isStart
        let opening = Task { await terminal.open() }
        await waitUntil { !computer.heldCommands.isEmpty }
        let ending = Task { await terminal.end() }
        await settleTasks()
        computer.answer()
        await opening.value
        await ending.value
        #expect(computer.commands.last == .end("t1") && terminal.state == .ended(.endedOnPhone))
        #expect(computer.commands.count == 2)
    }

    @Test(arguments: [ComputerTerminalError.notSent, .answerLost])
    func aFailedEndDuringTheStartKeepsAWayToEnd(error: ComputerTerminalError) async {
        computer.holds = isStart
        computer.fail(error, isEnd)
        let opening = Task { await terminal.open() }
        await waitUntil { !computer.heldCommands.isEmpty }
        let ending = Task { await terminal.end() }
        await settleTasks()
        computer.answer()
        await opening.value
        await ending.value
        #expect(terminal.notice == ComputerTerminalProblem(error) && terminal.state == .running && !terminal.isEnding)
        #expect(computer.commands.filter(isEnd).count == 1)
        await terminal.end()
        #expect(terminal.state == .ended(.endedOnPhone) && computer.commands.filter(isEnd).count == 2)
    }

    /// With a lost answer the shell can run, so the person must read that.
    @Test(arguments: [ComputerTerminalError.notSent, .answerLost])
    func anEndDuringAStartThatFailsSendsNothing(error: ComputerTerminalError) async {
        computer.holds = isStart
        let opening = Task { await terminal.open() }
        await waitUntil { !computer.heldCommands.isEmpty }
        let ending = Task { await terminal.end() }
        await settleTasks()
        computer.answer(error)
        await opening.value
        await ending.value
        #expect(computer.commands.count == 1 && !terminal.isEnding)
        #expect(terminal.state == (error == .notSent ? .ended(.endedOnPhone) : .failed(.answerLost)))
    }

    /// The question "End?" can be open while the answer gets lost.
    @Test func anEndAfterALostStartDoesNotSayThatItEnded() async {
        computer.fail(ComputerTerminalError.answerLost, isStart)
        await terminal.open()
        await terminal.end()
        #expect(terminal.state == .failed(.answerLost) && !terminal.isEnding && computer.commands.count == 1)
    }

    @Test func anEndDuringFaceIDStartsNothing() async {
        confirming.onConfirm = { [terminal] in await terminal.end() }
        await terminal.open()
        #expect(computer.commands.isEmpty && terminal.state == .ended(.endedOnPhone))
    }

    @Test func keepRunningDuringTheStartReadsNothing() async {
        computer.holds = isStart
        let opening = Task { await terminal.open() }
        await waitUntil { !computer.heldCommands.isEmpty }
        terminal.keepRunning()
        computer.answer()
        await opening.value
        #expect(terminal.state == .closed && computer.reads.isEmpty && computer.commands.count == 1)
    }

    @Test func theSwitchGoesOffDuringAnOpen() async {
        await open()
        terminal.phoneLocked()
        computer.holds = isOpen
        let opening = Task { await terminal.open() }
        await waitUntil { !computer.heldCommands.isEmpty }
        terminal.notAllowed()
        computer.answer()
        await opening.value
        #expect(terminal.state == .ended(.switchedOff) && screen.text.isEmpty && !terminal.canType)
    }

    @Test(arguments: ["stream", "end", "resize", "input", "reopen"])
    func aCallThatIsNotAllowedRemovesTheOutput(call: String) async {
        let error = ComputerTerminalError.refused(.notAllowed)
        await open()
        switch call {
        case "stream": computer.closeStream(error)
        case "end":
            computer.fail(error, isEnd)
            await terminal.end()
        case "resize":
            computer.fail(error, isResize)
            terminal.sizeChanged(.init(columns: 50, rows: 30))
        case "input":
            computer.fail(error, isSend)
            type("a")
        default:
            computer.closeStream(ComputerTerminalError.notSent)
            await waitUntil { terminal.state == .failed(.notSent) }
            computer.fail(error, isOpen)
            await terminal.open()
        }
        await waitUntil { terminal.isEnded }
        #expect(terminal.state == .ended(.switchedOff) && screen.text.isEmpty)
    }

    @Test func theSwitchAlsoRemovesTheOutputOfAnEndedTerminal() async {
        await open()
        computer.emit(.ended(.shellExited))
        await waitUntil { terminal.isEnded }
        terminal.notAllowed()
        #expect(terminal.state == .ended(.shellExited) && screen.text.isEmpty)
    }

    // MARK: - What a program asks for

    @Test func aProgramThatSetsTheClipboardGetsOnlyANotice() async {
        await terminal.open()
        await waitUntil { computer.reads.count == 1 }
        screen.onShow = { $0?.programTriedToCopy() }
        computer.reload("old")
        await waitUntil { screen.text == "old" }
        #expect(terminal.notice == nil)
        computer.output("new", at: 3)
        await waitUntil { screen.text == "oldnew" }
        #expect(terminal.notice == .copyRefused && computer.sent.isEmpty)
        terminal.hideNotice()
        #expect(terminal.notice == nil)
    }

    @Test func aLinkOpensOnlyAfterASecondTapOnItsRealAddress() async {
        await open()
        computer.output("\u{1B}]8;;https://example.com\u{07}click\u{1B}]8;;\u{07}", at: 2)
        await settleTasks()
        #expect(terminal.linkQuestion == nil)
        terminal.tappedLink("https://example.com/a?b=c")
        #expect(terminal.linkQuestion?.absoluteString == "https://example.com/a?b=c")
        terminal.closeLink()
        #expect(terminal.linkQuestion == nil)
    }

    @Test(arguments: [
        "file:///etc/passwd", "tel:123", "skynet-ios://pair", "javascript:alert(1)", "https://", "example.com",
        "https://github.com@evil.example", "",
    ])
    func otherLinksAreRefused(link: String) async {
        await open()
        terminal.tappedLink(link)
        #expect(terminal.linkQuestion == nil && terminal.notice == .linkRefused)
    }
}
