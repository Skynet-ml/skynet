import Foundation

/// A message with the places that the person did not write, such as a question of the agent. The server starts
/// no command and loads no file or skill for a name in such a place.
public struct ChatWrittenText: Sendable, Equatable {
    /// A place in the text, in code points, the unit in which the server counts.
    public struct Part: Sendable, Equatable {
        public var start: Int
        public var end: Int

        var json: ChatJSON { .array([.integer(Int64(start)), .integer(Int64(end))]) }
    }

    public private(set) var text = ""
    public private(set) var parts: [Part] = []
    private var length = 0

    public init(_ text: String = "") {
        add(text)
    }

    /// Add text of the person or of the app.
    mutating func add(_ more: String) {
        text += more
        length += more.unicodeScalars.count
    }

    /// Add text of the agent. As on the web, it can hold no mark of the server, and it cannot make a file card.
    mutating func addAgentText(_ more: String) {
        let clean = more.replacingOccurrences(of: "[\u{2063}\u{2064}]", with: "", options: .regularExpression)
            .replacingOccurrences(
                of: "<(?=/?(?:pasted_text|attached_file|line_comment)\\b)", with: "< ", options: .regularExpression)
        let start = length
        add(clean)
        if length > start { parts.append(Part(start: start, end: length)) }
    }
}
