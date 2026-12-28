#if canImport(SwiftTerm)
import Foundation
import SwiftTerm
import Testing

@testable import Skynet

/// Checks what the app needs from the pinned version of the library. A new version must pass this too.
@Suite struct ComputerTerminalLibraryTests {
    private final class Program: TerminalDelegate {
        var sent = ""
        var copied: [Data] = []
        var clipboardReads = 0

        func send(source: Terminal, data: ArraySlice<UInt8>) { sent += String(decoding: data, as: UTF8.self) }
        func clipboardCopy(source: Terminal, content: Data) { copied.append(content) }
        func clipboardRead(source: Terminal) -> Data? {
            clipboardReads += 1
            return nil
        }
    }

    private let program = Program()
    private let terminal: Terminal

    init() { terminal = Terminal(delegate: program, options: TerminalOptions(cols: 40, rows: 5)) }

    private var line: String { terminal.getLine(row: 0)?.translateToString(trimRight: true) ?? "" }

    @Test func theStringTerminatorEndsACutSequence() {
        for cut in ["\u{1B}[12", "\u{1B}]52;c;aGk=", "\u{1B}P+q", "\u{1B}", "\u{1B}(", "\u{1B}_G"] {
            terminal.resetToInitialState()
            terminal.feed(text: cut)
            terminal.feed(byteArray: [0x1B, 0x5C])
            terminal.feed(text: "ok")
            #expect(line == "ok")
        }
    }

    @Test func theAnswerToAProgramArrivesBeforeFeedReturns() {
        terminal.feed(text: "\u{1B}[6n")
        #expect(program.sent == "\u{1B}[1;1R")
    }

    @Test func aFocusReportHasTheFormThatTheAppKnows() {
        terminal.feed(text: "\u{1B}[?1004h")
        program.sent = ""
        terminal.setTerminalFocus(true)
        terminal.setTerminalFocus(false)
        #expect(program.sent == "\u{1B}[I\u{1B}[O")
    }

    @Test func theModesFollowTheProgramAndAReset() {
        terminal.feed(text: "\u{1B}[?1h\u{1B}[?2004h")
        #expect(terminal.applicationCursor && terminal.bracketedPasteMode)
        terminal.resetToInitialState()
        #expect(!terminal.applicationCursor && !terminal.bracketedPasteMode)
    }

    @Test func theClipboardIsOnlyInTheHandsOfTheDelegate() {
        terminal.feed(text: "\u{1B}]52;c;aGk=\u{07}")
        #expect(program.copied == [Data("hi".utf8)])
        terminal.feed(text: "\u{1B}]52;c;?\u{07}")
        #expect(program.clipboardReads == 1 && !program.sent.contains("aGk="))
    }
}
#endif
