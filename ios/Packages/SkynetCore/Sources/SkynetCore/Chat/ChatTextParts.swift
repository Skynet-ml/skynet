import Foundation

/// One part of a plain text of the chat, as one row of the list.
///
/// One view with a text of many screens stops the app. So a long text has several parts, and no part of it
/// is left out. A short text has one part with the whole text. Answers and plans are Markdown, and the
/// document of a Markdown text has its own parts.
public struct ChatTextPart: Sendable, Equatable {
    public enum Kind: Sendable, Equatable {
        /// The files of the message are at its last part.
        case user(files: [ChatToolMedia])
        case narration
    }

    public let kind: Kind
    /// Without the line breaks at the cut, because the parts are rows with a space between them.
    public let text: String
    public let isFirst: Bool

    /// What VoiceOver reads for a message of the person. `author` is the word for them. On the screen, the
    /// place of the row says that.
    public func spoken(author: String) -> String {
        guard case let .user(files) = kind else { return text }
        return chatSpoken([isFirst ? author : nil, text] + files.map(\.shownName))
    }
}

extension ChatToolMedia {
    public var shownName: String { name.flatMap { $0.isEmpty ? nil : $0 } ?? kind }
}

/// Joins the parts of a label that have words.
public func chatSpoken(_ parts: [String?]) -> String {
    parts.compactMap { $0?.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
        .joined(separator: ", ")
}

/// Cuts a plain text into parts while it grows.
///
/// A cut depends only on the text before it. So text that comes later changes only the last part, and the
/// rows of the other parts stay as they are.
struct ChatTextCutter {
    /// From this size, in bytes, a part ends at the next empty line.
    static let wanted = 4_000
    /// From this size, a part ends at the next line end.
    static let large = 6_000
    /// No part is larger.
    static let largest = 8_000

    /// The parts that later text cannot change.
    private(set) var finished: [String] = []
    /// The text of the finished parts, with the line breaks at the cuts.
    private var done = ""

    /// The parts of `text`. It is fast when `text` begins with the text of the last call.
    mutating func parts(_ text: String) -> [String] {
        if !text.begins(with: done) { self = ChatTextCutter() }
        var rest = text.utf8.dropFirst(done.utf8.count)
        while let cut = Self.cut(rest) {
            var part = rest[..<cut.end]
            // Empty lines at the cut are nothing more than a space.
            while part.last == 10 {
                part = part.dropLast()
                if part.last == 13 { part = part.dropLast() }
                if !cut.isEmptyLine { break }
            }
            finished.append(String(Substring(part)))
            rest = rest[cut.end...]
        }
        let end = rest.startIndex
        if text.utf8.distance(from: text.startIndex, to: end) != done.utf8.count { done = String(text[..<end]) }
        return rest.isEmpty ? finished : finished + [String(Substring(rest))]
    }

    private struct Cut {
        let end: String.Index
        var isEmptyLine = false
    }

    /// The first cut in `text`; nil when it can still be one part.
    private static func cut(_ text: Substring.UTF8View) -> Cut? {
        guard text.count > wanted else { return nil }
        var size = 0
        var line = text.startIndex
        while let end = text[line...].firstIndex(of: 10) {
            let length = text.distance(from: line, to: end) + 1
            if size + length > largest { break }
            let content = text[line..<end]
            size += length
            line = text.index(after: end)
            // The text after the cut can still be on its way, but the cut is already sure.
            if size >= wanted, content.allSatisfy({ $0 == 32 || $0 == 9 || $0 == 13 }) {
                return Cut(end: line, isEmptyLine: true)
            }
            if size >= large { return Cut(end: line) }
        }
        // Without a line end, the last line decides only when it is too large.
        guard text.count > largest else { return nil }
        if size >= wanted { return Cut(end: line) }
        let limit = text.index(text.startIndex, offsetBy: largest)
        let space = text[line..<limit].lastIndex(of: 32).map { text.index(after: $0) }
        return Cut(end: space ?? wholeCharacters(text, before: limit))
    }

    /// The last place before `limit` that cuts no character, such as a letter with its accents or a flag.
    private static func wholeCharacters(_ text: Substring.UTF8View, before limit: String.Index) -> String.Index {
        var place = text.startIndex
        for character in Substring(text) {
            let next = text.index(place, offsetBy: character.utf8.count)
            if next > limit { break }
            place = next
        }
        if place > text.startIndex { return place }
        // One character is larger than a part. The cut goes between two of its code points.
        place = limit
        while text[place] & 0xC0 == 0x80 { place = text.index(before: place) }
        return place
    }
}
