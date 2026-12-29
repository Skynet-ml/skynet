/// A key of the row above the keyboard. The row also has a paste button.
enum ComputerTerminalKey: Hashable, CaseIterable {
    case escape, tab, control, left, down, up, right, pipe, slash, dash, tilde

    /// Ctrl+C.
    static let interrupt: [UInt8] = [0x03]

    /// What the row shows.
    var label: String {
        switch self {
        case .escape: "esc"
        case .tab: "tab"
        case .control: "ctrl"
        case .left: "←"
        case .down: "↓"
        case .up: "↑"
        case .right: "→"
        case .pipe: "|"
        case .slash: "/"
        case .dash: "-"
        case .tilde: "~"
        }
    }

    /// What the key sends. The Control key itself sends nothing.
    func bytes(isControlOn: Bool, usesApplicationCursor: Bool) -> [UInt8] {
        switch self {
        case .escape: [0x1B]
        case .tab: [0x09]
        case .control: []
        case .up: arrow("A", isControlOn, usesApplicationCursor)
        case .down: arrow("B", isControlOn, usesApplicationCursor)
        case .right: arrow("C", isControlOn, usesApplicationCursor)
        case .left: arrow("D", isControlOn, usesApplicationCursor)
        case .pipe, .slash, .dash, .tilde:
            isControlOn ? Self.withControl(Array(label.utf8)) : Array(label.utf8)
        }
    }

    private func arrow(_ letter: String, _ isControlOn: Bool, _ usesApplicationCursor: Bool) -> [UInt8] {
        let start = isControlOn ? "\u{1B}[1;5" : usesApplicationCursor ? "\u{1B}O" : "\u{1B}["
        return Array((start + letter).utf8)
    }

    /// The input of one key together with Control. Input that has no such form stays as it is.
    static func withControl(_ input: [UInt8]) -> [UInt8] {
        guard input.count == 1, let byte = input.first else { return input }
        switch byte {
        case UInt8(ascii: "?"): return [0x7F]
        case UInt8(ascii: "/"): return [0x1F]
        case UInt8(ascii: " "): return [0]
        case 0x40...0x7E: return [byte & 0x1F]
        default: return input
        }
    }
}
