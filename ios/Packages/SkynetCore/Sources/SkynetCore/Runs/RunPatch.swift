import Foundation

/// One changed file of a version. A version is a git patch against the run's fixed commit.
public struct RunFileChange: Sendable, Equatable, Identifiable {
    public enum Kind: Sendable, Equatable {
        case added, deleted, modified, renamed
    }

    public struct Hunk: Sendable, Equatable {
        public let oldStart: Int
        public let oldCount: Int
        public let newStart: Int
        public let newCount: Int
        /// The lines with their first character: space, `+`, `-` or `\`.
        public let lines: [String]
    }

    /// The path in the version. For a deleted file, the old path.
    public let path: String
    /// The path at the fixed commit; `nil` for a new file.
    public let oldPath: String?
    public let kind: Kind
    public let isBinary: Bool
    public let hunks: [Hunk]
    // Counted one time: a page draws its rows again with each change of the run.
    public let addedCount: Int
    public let removedCount: Int
    public var id: String { path }

    init(path: String, oldPath: String?, kind: Kind, isBinary: Bool, hunks: [Hunk]) {
        self.path = path
        self.oldPath = oldPath
        self.kind = kind
        self.isBinary = isBinary
        self.hunks = hunks
        func count(_ mark: Character) -> Int {
            hunks.reduce(0) { sum, hunk in sum + hunk.lines.count { $0.utf8.first == mark.asciiValue } }
        }
        addedCount = count("+")
        removedCount = count("-")
    }

    /// The change as the unified diff of one file, for the diff view.
    public var unifiedDiff: String {
        var lines = [
            "--- " + (kind == .added ? "/dev/null" : RunPatch.quote("a/" + (oldPath ?? path))),
            "+++ " + (kind == .deleted ? "/dev/null" : RunPatch.quote("b/" + path)),
        ]
        if isBinary { lines.append("Binary files differ") }
        for hunk in hunks {
            lines.append("@@ -\(hunk.oldStart),\(hunk.oldCount) +\(hunk.newStart),\(hunk.newCount) @@")
            lines += hunk.lines
        }
        return lines.joined(separator: "\n")
    }
}

/// Reads a git patch, and gives a file's text with its change applied. It follows the web's
/// `repo-patch.ts`, so both show the same files.
///
/// Lines split on the byte 10. Swift reads CR LF as one character, so a split of the string would miss it.
enum RunPatch {
    static func parse(_ patch: String) -> [RunFileChange] {
        guard patch.utf8.count > 0 else { return [] }
        var lines = split(patch)
        if lines.last == "" { lines.removeLast() }
        var changes: [RunFileChange] = []
        var draft: Draft?
        var index = 0
        while index < lines.count {
            let line = lines[index]
            index += 1
            if line.hasPrefix("diff --git ") {
                if let draft { changes.append(draft.change) }
                draft = Draft(header: String(line.dropFirst("diff --git ".count)))
            } else if draft != nil, let hunk = readHunk(line, lines, &index) {
                draft?.hunks.append(hunk)
            } else if draft?.hunks.isEmpty == true, draft?.isBinary == false {
                draft?.readHeader(line)
            }
        }
        if let draft { changes.append(draft.change) }
        return changes
    }

    /// The new text of a file, or `nil` when the change does not fit the text exactly.
    static func apply(_ change: RunFileChange, to base: String) -> String? {
        guard !change.isBinary else { return nil }
        if change.kind == .deleted { return "" }
        if change.hunks.isEmpty { return base }
        var source = base.isEmpty ? [] : split(base)
        var endsWithNewline = source.last == ""
        if endsWithNewline { source.removeLast() }
        var output: [String] = []
        var cursor = 0
        for hunk in change.hunks {
            let start = hunk.oldCount == 0 ? hunk.oldStart : hunk.oldStart - 1
            guard start >= cursor, start <= source.count else { return nil }
            output += source[cursor..<start]
            cursor = start
            var last: UInt8?
            var newSideHasNoNewline = false
            for line in hunk.lines {
                let mark = line.utf8.first
                let body = String(decoding: line.utf8.dropFirst(), as: UTF8.self)
                switch mark {
                case UInt8(ascii: "\\"):
                    if last != UInt8(ascii: "-") { newSideHasNoNewline = true }
                    continue
                case UInt8(ascii: "+"):
                    output.append(body)
                default:
                    guard cursor < source.count, source[cursor] == body else { return nil }
                    cursor += 1
                    if mark == UInt8(ascii: " ") { output.append(body) }
                }
                last = mark
            }
            // Only a hunk that reaches the end of the old file can change its last newline.
            if cursor == source.count { endsWithNewline = !newSideHasNoNewline }
        }
        output += source[cursor...]
        return output.isEmpty ? "" : output.joined(separator: "\n") + (endsWithNewline ? "\n" : "")
    }

    private static func split(_ text: String) -> [String] {
        text.utf8.split(separator: 10, omittingEmptySubsequences: false).map { String(decoding: $0, as: UTF8.self) }
    }

    private static func readHunk(_ line: String, _ lines: [String], _ index: inout Int) -> RunFileChange.Hunk? {
        guard line.hasPrefix("@@ -"), let match = line.firstMatch(of: /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/),
            let oldStart = Int(match.1), let newStart = Int(match.3)
        else { return nil }
        let oldCount = match.2.flatMap { Int($0) } ?? 1
        let newCount = match.4.flatMap { Int($0) } ?? 1
        var body: [String] = []
        var oldSeen = 0
        var newSeen = 0
        reading: while index < lines.count, oldSeen < oldCount || newSeen < newCount {
            let line = lines[index]
            switch line.utf8.first {
            case UInt8(ascii: "\\"):
                break
            case UInt8(ascii: "+"):
                newSeen += 1
            case UInt8(ascii: "-"):
                oldSeen += 1
            case UInt8(ascii: " "), nil:
                oldSeen += 1
                newSeen += 1
            default:
                break reading
            }
            // Some tools cut the space off an empty line that did not change.
            body.append(line.isEmpty ? " " : line)
            index += 1
        }
        if index < lines.count, lines[index].utf8.first == UInt8(ascii: "\\") {
            body.append(lines[index])
            index += 1
        }
        return .init(oldStart: oldStart, oldCount: oldCount, newStart: newStart, newCount: newCount, lines: body)
    }

    private struct Draft {
        var oldPath: String?
        var newPath: String?
        var isNew = false
        var isDeleted = false
        var isRename = false
        var isBinary = false
        var hunks: [RunFileChange.Hunk] = []

        init(header: String) {
            if let paths = Self.headerPaths(header) { (oldPath, newPath) = paths }
        }

        mutating func readHeader(_ line: String) {
            func rest(_ prefix: String) -> String? {
                line.hasPrefix(prefix) ? String(decoding: line.utf8.dropFirst(prefix.utf8.count), as: UTF8.self) : nil
            }
            if line.hasPrefix("new file mode") {
                isNew = true
            } else if line.hasPrefix("deleted file mode") {
                isDeleted = true
            } else if let path = rest("rename from ") ?? rest("copy from ") {
                isRename = line.hasPrefix("rename")
                oldPath = unquote(path)
            } else if let path = rest("rename to ") ?? rest("copy to ") {
                isRename = line.hasPrefix("rename")
                newPath = unquote(path)
            } else if let marker = rest("--- ") {
                let path = unquote(marker.split(separator: "\t").first.map(String.init) ?? "")
                if path == "/dev/null" {
                    isNew = true
                } else if path.hasPrefix("a/") {
                    oldPath = String(path.dropFirst(2))
                }
            } else if let marker = rest("+++ ") {
                let path = unquote(marker.split(separator: "\t").first.map(String.init) ?? "")
                if path == "/dev/null" {
                    isDeleted = true
                } else if path.hasPrefix("b/") {
                    newPath = String(path.dropFirst(2))
                }
            } else if line.hasPrefix("GIT binary patch")
                || (line.hasPrefix("Binary files ") && line.hasSuffix(" differ"))
            {
                isBinary = true
            }
        }

        var change: RunFileChange {
            let kind: RunFileChange.Kind =
                isNew ? .added : isDeleted ? .deleted : isRename && oldPath != newPath ? .renamed : .modified
            let path = (kind == .deleted ? oldPath : newPath) ?? oldPath ?? ""
            return RunFileChange(
                path: path, oldPath: kind == .added ? nil : oldPath ?? path, kind: kind, isBinary: isBinary,
                hunks: hunks)
        }

        /// The paths of `a/X b/Y`. A bare name with a space is not clear, but git prints the same path
        /// twice, and a rename has its own lines.
        private static func headerPaths(_ text: String) -> (String, String)? {
            if text.hasPrefix("\"") || text.hasSuffix("\"") {
                guard let split = text.firstRange(of: /[^\\]"? (?="?b\/)/) else { return nil }
                let end = text.index(before: split.upperBound)
                let old = unquote(String(text[..<end]))
                let new = unquote(String(text[split.upperBound...]))
                guard old.hasPrefix("a/"), new.hasPrefix("b/") else { return nil }
                return (String(old.dropFirst(2)), String(new.dropFirst(2)))
            }
            let bytes = Array(text.utf8)
            guard bytes.count > 5, (bytes.count - 5) % 2 == 0, text.hasPrefix("a/") else { return nil }
            let half = (bytes.count - 5) / 2
            let first = bytes[2..<(2 + half)]
            guard bytes[(2 + half)...].starts(with: " b/".utf8), bytes[(5 + half)...].elementsEqual(first) else {
                return nil
            }
            let path = String(decoding: first, as: UTF8.self)
            return (path, path)
        }
    }

    /// Writes a path in quotes, as git does for a path with special characters.
    static func quote(_ path: String) -> String {
        "\"" + path.unicodeScalars.map { scalar in
            switch scalar {
            case "\\", "\"": "\\\(scalar)"
            case "\0"..<" ", "\u{7F}":
                "\\" + String(repeating: "0", count: scalar.value < 8 ? 2 : scalar.value < 64 ? 1 : 0)
                    + String(scalar.value, radix: 8)
            default: String(scalar)
            }
        }.joined() + "\""
    }

    /// Reads a path that git put in quotes. Its octal escapes are UTF-8 bytes.
    static func unquote(_ token: String) -> String {
        let bytes = Array(token.utf8)
        let quote = UInt8(ascii: "\"")
        guard bytes.count >= 2, bytes.first == quote, bytes.last == quote else { return token }
        let escapes: [UInt8: UInt8] = [
            UInt8(ascii: "a"): 7, UInt8(ascii: "b"): 8, UInt8(ascii: "t"): 9, UInt8(ascii: "n"): 10,
            UInt8(ascii: "v"): 11, UInt8(ascii: "f"): 12, UInt8(ascii: "r"): 13,
        ]
        let body = bytes[1..<(bytes.count - 1)]
        var output: [UInt8] = []
        var index = body.startIndex
        while index < body.endIndex {
            guard body[index] == UInt8(ascii: "\\"), index + 1 < body.endIndex else {
                output.append(body[index])
                index += 1
                continue
            }
            let digits = body[(index + 1)...].prefix(3)
            if digits.count == 3, let value = UInt8(String(decoding: digits, as: UTF8.self), radix: 8) {
                output.append(value)
                index += 4
            } else {
                output.append(escapes[body[index + 1]] ?? body[index + 1])
                index += 2
            }
        }
        return String(decoding: output, as: UTF8.self)
    }
}
