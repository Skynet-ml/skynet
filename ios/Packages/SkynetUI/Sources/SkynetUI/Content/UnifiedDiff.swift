/// The files of a unified diff, as `git diff` or a model writes it.
public struct UnifiedDiff: Equatable, Sendable {
    public private(set) var files: [DiffFile] = []

    public init(_ text: String) {
        var reader = DiffReader()
        for line in text.utf8.split(separator: UInt8(ascii: "\n"), omittingEmptySubsequences: false) {
            // A row is one line, so the CR of a Windows file does not show.
            reader.add(line.last == UInt8(ascii: "\r") ? line.dropLast() : line)
        }
        files = reader.finish()
    }
}

public struct DiffFile: Equatable, Sendable {
    public enum Status: Equatable, Sendable { case added, deleted, modified, renamed, copied }

    public enum Row: Equatable, Sendable {
        case hunk(DiffHunk)
        case line(DiffLine)
    }

    static let pageSize = 200

    /// The new path, or the old path of a deleted file; empty when the diff has none.
    public let path: String
    /// The path before a rename or a copy.
    public let oldPath: String?
    public let status: Status
    public let isBinary: Bool
    public let addedCount: Int
    public let deletedCount: Int
    /// The hunk headers and lines in their order.
    public let rows: [Row]

    /// How many parts a view opens one after the other.
    public var pageCount: Int { (rows.count + Self.pageSize - 1) / Self.pageSize }

    public func page(_ index: Int) -> ArraySlice<Row> {
        guard index >= 0, index < pageCount else { return [] }
        return rows[index * Self.pageSize..<min((index + 1) * Self.pageSize, rows.count)]
    }

    /// The digits of the largest line number.
    var numberWidth: Int {
        let largest = rows.reduce(0) { largest, row in
            guard case .hunk(let hunk) = row else { return largest }
            return max(largest, hunk.oldStart + hunk.oldCount, hunk.newStart + hunk.newCount)
        }
        return String(largest).count
    }
}

public struct DiffHunk: Equatable, Sendable {
    public let oldStart: Int
    public let oldCount: Int
    public let newStart: Int
    public let newCount: Int
    /// The function or section that git writes after the numbers.
    public let section: String

    var text: String { "@@ -\(oldStart),\(oldCount) +\(newStart),\(newCount) @@ \(section)" }
}

public struct DiffLine: Equatable, Sendable {
    public enum Kind: Equatable, Sendable { case context, added, deleted }

    public let kind: Kind
    public let text: String
    public let oldNumber: Int?
    public let newNumber: Int?
    /// The file has no line end after this line.
    public internal(set) var isWithoutLineEnd = false

    /// The start of a very long line. A text view needs seconds for a line of a minified file.
    /// As in a code block, a line that is too wide for the system goes on below.
    var shownText: String {
        let limit = 4000
        guard text.utf8.count > CodeTokenCache.longestLine else { return TextDirection.leftToRight(text) }
        let start = text.count > limit ? text.prefix(limit) + "…" : text
        var column = 0
        return TextDirection.leftToRight(CodeTokenCache.breakingLongLines(start, column: &column))
    }

    /// Both line numbers, each on a fixed width, and the sign. A text view drops normal spaces at the ends.
    func gutter(numberWidth: Int) -> String {
        func column(_ number: Int?) -> String {
            let digits = number.map(String.init) ?? ""
            return String(repeating: "\u{A0}", count: max(0, numberWidth - digits.count)) + digits
        }
        let sign = switch kind {
        case .context: "\u{A0}"
        case .added: "+"
        case .deleted: "−"
        }
        return "\(column(oldNumber)) \(column(newNumber)) \(sign)"
    }
}

private struct DiffReader {
    typealias Line = Substring.UTF8View

    private struct Draft {
        var oldPath: String?
        var newPath: String?
        var status = DiffFile.Status.modified
        var isBinary = false
        var hasMarkers = false
        var addedCount = 0
        var deletedCount = 0
        var rows: [DiffFile.Row] = []
    }

    private var files: [DiffFile] = []
    private var draft: Draft?
    // The lines that the open hunk still has. They tell a deleted "-- x" from a file header.
    private var oldLeft = 0
    private var newLeft = 0
    private var oldNumber = 0
    private var newNumber = 0

    mutating func add(_ line: Line) {
        if line.first == UInt8(ascii: "\\") { return markLastLine() }
        if oldLeft > 0 || newLeft > 0 {
            if addToHunk(line) { return }
            oldLeft = 0
            newLeft = 0
        }
        let text = Substring(line)
        if text.hasPrefix("diff --git ") {
            endFile()
            let paths = Self.headerPaths(text.dropFirst(11))
            draft = Draft(oldPath: paths?.old, newPath: paths?.new)
        } else if text.hasPrefix("@@ "), let hunk = Self.hunk(text) {
            if draft == nil { draft = Draft() }
            (oldLeft, newLeft, oldNumber, newNumber) = (hunk.oldCount, hunk.newCount, hunk.oldStart, hunk.newStart)
            draft?.rows.append(.hunk(hunk))
        } else {
            addHeader(text)
        }
    }

    mutating func finish() -> [DiffFile] {
        endFile()
        return files
    }

    private mutating func addToHunk(_ line: Line) -> Bool {
        let kind: DiffLine.Kind
        switch line.first {
        case UInt8(ascii: "+") where newLeft > 0: kind = .added
        case UInt8(ascii: "-") where oldLeft > 0: kind = .deleted
        // Some tools remove the space of an empty line.
        case UInt8(ascii: " ") where oldLeft > 0 && newLeft > 0, nil where oldLeft > 0 && newLeft > 0: kind = .context
        default: return false
        }
        let isOld = kind != .added, isNew = kind != .deleted
        draft?.rows.append(.line(DiffLine(
            kind: kind, text: String(line.dropFirst()) ?? "",
            oldNumber: isOld ? oldNumber : nil, newNumber: isNew ? newNumber : nil
        )))
        if isOld {
            oldNumber += 1
            oldLeft -= 1
        }
        if isNew {
            newNumber += 1
            newLeft -= 1
        }
        if kind == .added { draft?.addedCount += 1 }
        if kind == .deleted { draft?.deletedCount += 1 }
        return true
    }

    private mutating func markLastLine() {
        guard let last = draft?.rows.indices.last, case .line(var line)? = draft?.rows[last] else { return }
        line.isWithoutLineEnd = true
        draft?.rows[last] = .line(line)
    }

    private mutating func addHeader(_ line: Substring) {
        if line.hasPrefix("--- ") {
            // Without a "diff --git" line, this is the first line of the next file.
            if draft == nil || draft?.hasMarkers == true || draft?.rows.isEmpty == false {
                endFile()
                draft = Draft()
            }
            draft?.hasMarkers = true
            if let path = Self.markerPath(line.dropFirst(4)) { draft?.oldPath = path } else { draft?.status = .added }
            return
        }
        guard draft != nil, draft?.rows.isEmpty == true else { return }
        if line.hasPrefix("+++ ") {
            if let path = Self.markerPath(line.dropFirst(4)) { draft?.newPath = path } else { draft?.status = .deleted }
        } else if line.hasPrefix("new file mode") {
            draft?.status = .added
        } else if line.hasPrefix("deleted file mode") {
            draft?.status = .deleted
        } else if line.hasPrefix("rename from ") {
            draft?.status = .renamed
            draft?.oldPath = Self.unquoted(line.dropFirst(12))
        } else if line.hasPrefix("rename to ") {
            draft?.newPath = Self.unquoted(line.dropFirst(10))
        } else if line.hasPrefix("copy from ") {
            draft?.status = .copied
            draft?.oldPath = Self.unquoted(line.dropFirst(10))
        } else if line.hasPrefix("copy to ") {
            draft?.newPath = Self.unquoted(line.dropFirst(8))
        } else if line.hasPrefix("GIT binary patch") || line.hasPrefix("Binary files ") {
            draft?.isBinary = true
        }
    }

    private mutating func endFile() {
        defer {
            draft = nil
            oldLeft = 0
            newLeft = 0
        }
        guard let draft else { return }
        var status = draft.status
        if status == .modified, let old = draft.oldPath, let new = draft.newPath, old != new { status = .renamed }
        files.append(DiffFile(
            path: (status == .deleted ? draft.oldPath : draft.newPath) ?? draft.oldPath ?? "",
            oldPath: status == .renamed || status == .copied ? draft.oldPath : nil,
            status: status, isBinary: draft.isBinary,
            addedCount: draft.addedCount, deletedCount: draft.deletedCount, rows: draft.rows
        ))
    }

    /// Reads `@@ -1,2 +3,4 @@ section`.
    private static func hunk(_ line: Substring) -> DiffHunk? {
        let parts = line.split(separator: " ", maxSplits: 4, omittingEmptySubsequences: false)
        guard parts.count >= 4, parts[3] == "@@", let old = range(parts[1], sign: "-"), let new = range(parts[2], sign: "+")
        else { return nil }
        return DiffHunk(
            oldStart: old.start, oldCount: old.count, newStart: new.start, newCount: new.count,
            section: parts.count > 4 ? String(parts[4]) : ""
        )
    }

    private static func range(_ text: Substring, sign: Character) -> (start: Int, count: Int)? {
        guard text.first == sign else { return nil }
        let numbers = text.dropFirst().split(separator: ",", omittingEmptySubsequences: false).map { part -> Int? in
            // A longer number is no line number, and a sum with it can overflow.
            part.utf8.count <= 9 && part.utf8.allSatisfy { (0x30...0x39).contains($0) } ? Int(part) : nil
        }
        guard (1...2).contains(numbers.count), let start = numbers[0] else { return nil }
        guard numbers.count == 2 else { return (start, 1) }
        return numbers[1].map { (start, $0) }
    }

    /// - Returns: `nil` for `/dev/null`.
    private static func markerPath(_ text: Substring) -> String? {
        let path = unquoted(text.prefix { $0 != "\t" })
        if path == "/dev/null" { return nil }
        return path.hasPrefix("a/") || path.hasPrefix("b/") ? String(path.dropFirst(2)) : path
    }

    /// The paths of `a/x b/x`. Names with spaces are clear only when both are equal.
    /// For a rename, git also writes the lines "rename from" and "rename to".
    private static func headerPaths(_ text: Substring) -> (old: String, new: String)? {
        let bytes = Array(text.utf8)
        if bytes.first != UInt8(ascii: "\""), bytes.last != UInt8(ascii: "\"") {
            let half = bytes.count / 2
            guard bytes.count % 2 == 1, bytes[half] == UInt8(ascii: " "), half > 2,
                  bytes[..<half].starts(with: "a/".utf8), bytes[(half + 1)...].starts(with: "b/".utf8),
                  bytes[2..<half] == bytes[(half + 3)...] else { return nil }
            let path = String(decoding: bytes[2..<half], as: UTF8.self)
            return (path, path)
        }
        var names: [String] = []
        var index = 0
        while index < bytes.count {
            var end = index
            if bytes[index] == UInt8(ascii: "\"") {
                end += 1
                while end < bytes.count, bytes[end] != UInt8(ascii: "\"") { end += bytes[end] == UInt8(ascii: "\\") ? 2 : 1 }
                end = min(end + 1, bytes.count)
            } else {
                while end < bytes.count, bytes[end] != UInt8(ascii: " ") { end += 1 }
            }
            if end > index { names.append(unquoted(Substring(decoding: bytes[index..<end], as: UTF8.self))) }
            index = end + 1
        }
        guard names.count == 2, names[0].hasPrefix("a/"), names[1].hasPrefix("b/") else { return nil }
        return (String(names[0].dropFirst(2)), String(names[1].dropFirst(2)))
    }

    /// Git writes a name with Hebrew letters as octal bytes in quotes.
    private static func unquoted(_ text: Substring) -> String {
        let bytes = Array(text.utf8)
        guard bytes.count >= 2, bytes.first == UInt8(ascii: "\""), bytes.last == UInt8(ascii: "\"") else {
            return String(text)
        }
        let body = bytes[1..<bytes.count - 1]
        var result: [UInt8] = []
        var index = body.startIndex
        while index < body.endIndex {
            guard body[index] == UInt8(ascii: "\\"), index + 1 < body.endIndex else {
                result.append(body[index])
                index += 1
                continue
            }
            let digits = body[(index + 1)...].prefix(3)
            if digits.count == 3, digits.allSatisfy({ (0x30...0x37).contains($0) }) {
                result.append(UInt8(truncatingIfNeeded: digits.reduce(0) { $0 * 8 + Int($1 - 0x30) }))
                index += 4
            } else {
                result.append(escapes[body[index + 1]] ?? body[index + 1])
                index += 2
            }
        }
        return String(decoding: result, as: UTF8.self)
    }

    private static let escapes: [UInt8: UInt8] = [
        UInt8(ascii: "a"): 7, UInt8(ascii: "b"): 8, UInt8(ascii: "t"): 9, UInt8(ascii: "n"): 10,
        UInt8(ascii: "v"): 11, UInt8(ascii: "f"): 12, UInt8(ascii: "r"): 13,
    ]
}
