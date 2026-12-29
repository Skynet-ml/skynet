/// The input that waits to go to the computer, and what a cut paste left behind.
///
/// A program reads everything after the start mark of a bracketed paste as text, also Return, until
/// the end mark comes. When input is dropped, the program can wait for a mark that never comes.
struct ComputerTerminalInput {
    enum Arrival { case yes, no, unknown }

    /// What closes a paste that was cut.
    enum PasteEnd: Equatable {
        /// The program surely waits for the end mark.
        case isOpen
        /// A mark was in a part with a lost answer.
        case canBeOpen

        /// A shell can take an end mark that it does not wait for as text: bash adds "~" to the line.
        /// An empty paste changes nothing there. If the paste is still open, the empty paste also closes it.
        var bytes: [UInt8] {
            switch self {
            case .isOpen: ComputerTerminalPaste.end
            case .canBeOpen: ComputerTerminalPaste.start + ComputerTerminalPaste.end
            }
        }
    }

    static let maxPartBytes = 16 * 1024

    var pasteEnd: PasteEnd?

    private var bytes: [UInt8] = []
    /// The bracketed pastes, counted from the first byte of all input.
    private var pastes: [Range<Int>] = []
    /// The pastes that `drop` cut while a part was on its way.
    private var cutPastes: [Range<Int>] = []
    /// The part on its way. It is empty between two calls.
    private var part = 0..<0

    var isEmpty: Bool { bytes.isEmpty }
    /// The computer takes a Ctrl+C that is alone in its part also when it has no space for other input.
    private(set) var isInterruptNext = false

    mutating func add(_ new: [UInt8], isBracketedPaste: Bool = false) {
        let start = part.upperBound + bytes.count
        if isBracketedPaste { pastes.append(start..<start + new.count) }
        bytes += new
    }

    /// Ctrl+C goes before everything that did not go out yet, and drops it.
    mutating func interrupt() {
        drop()
        bytes = ComputerTerminalKey.interrupt
        isInterruptNext = true
    }

    mutating func takePart() -> [UInt8] {
        var count = min(bytes.count, isInterruptNext ? ComputerTerminalKey.interrupt.count : Self.maxPartBytes)
        if count < bytes.count, !isInterruptNext {
            // Do not cut a character. Input that is not text has at most three such bytes to step over.
            while count > Self.maxPartBytes - 3, bytes[count] & 0xC0 == 0x80 { count -= 1 }
        }
        isInterruptNext = false
        defer { bytes.removeFirst(count) }
        part = part.upperBound..<part.upperBound + count
        return Array(bytes.prefix(count))
    }

    /// Forgets everything that did not go out yet. Call it before `partEnded` when the part failed.
    mutating func drop() {
        cutPastes += pastes.filter { $0.lowerBound < part.upperBound }
        pastes = []
        bytes = []
        isInterruptNext = false
    }

    mutating func partEnded(_ arrival: Arrival) {
        for paste in cutPastes { if let end = end(of: paste, arrival) { pasteEnd = end } }
        cutPastes = []
        pastes.removeAll { $0.upperBound <= part.upperBound }
        part = part.upperBound..<part.upperBound
    }

    private func end(of paste: Range<Int>, _ arrival: Arrival) -> PasteEnd? {
        let isStartBefore = paste.lowerBound + ComputerTerminalPaste.start.count <= part.lowerBound
        let isStartInPart = paste.lowerBound >= part.lowerBound
        let isEndInPart = paste.upperBound <= part.upperBound
        // Both marks arrived, or none of them.
        if isStartInPart, isEndInPart { return nil }
        switch arrival {
        case .yes: return isEndInPart ? nil : .isOpen
        case .no: return isStartInPart ? nil : isStartBefore ? .isOpen : .canBeOpen
        case .unknown: return isStartBefore && !isEndInPart ? .isOpen : .canBeOpen
        }
    }
}
