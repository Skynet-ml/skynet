import Foundation

/// One part of a text of the chat, as one row of the list.
///
/// One view with a text of many screens stops the app. So a long text has several parts, and no part of it
/// is left out. A short text has one part with the whole text.
public struct ChatTextPart: Sendable, Equatable {
    public enum Kind: Sendable, Equatable {
        /// Markdown. `openFence` is the first line of a code block that began in an earlier part, such as
        /// "```swift". Without it, the rest of the code would read as text.
        case answer(openFence: String?)
        case plan(openFence: String?)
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

/// Cuts a text into parts while it grows.
///
/// A cut depends only on the text before it. So text that comes later changes only the last part, and the
/// rows of the other parts stay as they are.
struct ChatTextCutter {
    struct Part: Equatable {
        let text: String
        let openFence: String?
    }

    /// From this size, in bytes, a part ends at the next empty line that is not in a code block.
    static let wanted = 4_000
    /// From this size, a part ends at the next line end.
    static let large = 6_000
    /// No part is larger.
    static let largest = 8_000

    /// The parts that later text cannot change.
    private(set) var finished: [Part] = []
    /// The text of the finished parts, with the line breaks at the cuts.
    private var done = ""
    private var openFence: String?

    /// The parts of `text`. It is fast when `text` begins with the text of the last call.
    mutating func parts(_ text: String) -> [Part] {
        if !text.begins(with: done) { self = ChatTextCutter() }
        var rest = text.utf8.dropFirst(done.utf8.count)
        while let cut = Self.cut(rest, openFence) {
            var part = rest[..<cut.end]
            // Only an empty line outside of code is nothing more than a space.
            while part.last == 10 {
                part = part.dropLast()
                if part.last == 13 { part = part.dropLast() }
                if !cut.isEmptyLine { break }
            }
            finished.append(Part(text: String(Substring(part)), openFence: openFence))
            openFence = cut.openFence
            rest = rest[cut.end...]
        }
        let end = rest.startIndex
        if text.utf8.distance(from: text.startIndex, to: end) != done.utf8.count { done = String(text[..<end]) }
        return rest.isEmpty ? finished : finished + [Part(text: String(Substring(rest)), openFence: openFence)]
    }

    private struct Cut {
        let end: String.Index
        let openFence: String?
        let isEmptyLine: Bool
    }

    /// The first cut in `text`; nil when it can still be one part.
    private static func cut(_ text: Substring.UTF8View, _ openFence: String?) -> Cut? {
        guard text.count > wanted else { return nil }
        var fence = openFence
        var size = 0
        var line = text.startIndex
        while let end = text[line...].firstIndex(of: 10) {
            let length = text.distance(from: line, to: end) + 1
            if size + length > largest { break }
            let content = text[line..<end]
            fence = Self.fence(content, after: fence)
            size += length
            line = text.index(after: end)
            // The text after the cut can still be on its way, but the cut is already sure.
            let isEmpty = content.allSatisfy { $0 == 32 || $0 == 9 || $0 == 13 }
            if fence == nil, isEmpty, size >= wanted { return Cut(end: line, openFence: nil, isEmptyLine: true) }
            if size >= large { return Cut(end: line, openFence: fence, isEmptyLine: false) }
        }
        // Without a line end, the last line decides only when it is too large.
        guard text.count > largest else { return nil }
        if size >= wanted { return Cut(end: line, openFence: fence, isEmptyLine: false) }
        let limit = text.index(text.startIndex, offsetBy: largest)
        let space = text[line..<limit].lastIndex(of: 32).map { text.index(after: $0) }
        return Cut(end: space ?? wholeCharacters(text, before: limit), openFence: fence, isEmptyLine: false)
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

    /// The code block that is open after `line`, as Markdown has it: three or more backticks or tildes open it,
    /// and at least as many of the same close it.
    private static func fence(_ line: Substring.UTF8View, after open: String?) -> String? {
        let start = line.prefix { $0 == 32 }
        guard start.count < 4 else { return open }
        let content = line[start.endIndex...]
        guard let mark = content.first, mark == 96 || mark == 126 else { return open }
        let marks = content.prefix { $0 == mark }.count
        guard marks >= 3 else { return open }
        let info = content.dropFirst(marks)
        guard let open else {
            // A line such as "```a``` b" is code inside of text.
            return mark == 96 && info.contains(96) ? nil : String(Substring(content))
        }
        let closes = open.utf8.first == mark && marks >= open.utf8.prefix { $0 == mark }.count
            && info.allSatisfy { $0 == 32 || $0 == 9 || $0 == 13 }
        return closes ? nil : open
    }
}

extension String {
    /// Compares the bytes. `hasPrefix` compares characters, which is slow for each piece of a long answer.
    fileprivate func begins(with other: String) -> Bool {
        let fast = utf8.withContiguousStorageIfAvailable { text in
            other.utf8.withContiguousStorageIfAvailable { other in
                text.count >= other.count
                    && (other.isEmpty || memcmp(text.baseAddress!, other.baseAddress!, other.count) == 0)
            }
        }
        return (fast ?? nil) ?? utf8.starts(with: other.utf8)
    }
}
