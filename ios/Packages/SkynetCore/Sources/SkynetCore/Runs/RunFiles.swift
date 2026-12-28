import Foundation

/// The files of the best version: the repository at the run's fixed commit, with the version's changes.
public struct RunFiles: Sendable, Equatable {
    public struct File: Sendable, Equatable, Identifiable {
        public let path: String
        /// `nil` for a file that the version does not change.
        public let change: RunFileChange?
        public var id: String { path }

        /// The language for the code view: the ending of the name, or the whole name of a file such as `Makefile`.
        public var language: String {
            let name = path.split(separator: "/").last?.lowercased() ?? ""
            if ["dockerfile", "makefile"].contains(name) { return name }
            // The dot of a name such as ".gitignore" starts no ending.
            guard let dot = name.dropFirst().lastIndex(of: ".") else { return "" }
            let ending = name[name.index(after: dot)...]
            // Another character could change the first line of the code block.
            return ending.allSatisfy { $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "+") } ? String(ending) : ""
        }

        /// The text of this file as one Markdown code block. The code view takes no other text.
        ///
        /// The block has no closing mark: it ends with the text, so no line of the file can end it early.
        public func codeBlock(_ text: String) -> String {
            var (longest, count) = (0, 0)
            for byte in text.utf8 {
                count = byte == UInt8(ascii: "`") ? count + 1 : 0
                longest = max(longest, count)
            }
            return String(repeating: "`", count: max(3, longest + 1)) + "\(language)\n\(text)"
        }
    }

    /// The files in path order, without the files that the version deletes.
    public let files: [File]
    public let changed: [File]
    public let unchanged: [File]
    /// False when the list has only the changed files, or when the host cut a very large tree.
    public let isComplete: Bool

    /// The changed files alone, which need no request.
    init(changes: [RunFileChange]) {
        self.init(paths: [], changes: changes, isComplete: false)
    }

    init(tree: RunJSON, changes: [RunFileChange]) throws(RunFailure) {
        guard tree["entries"].isArray else { throw .unreadable }
        let paths = tree["entries"].array.compactMap { $0["type"].string == "file" ? $0["path"].string : nil }
        self.init(paths: paths, changes: changes, isComplete: !(tree["truncated"].bool ?? false))
    }

    private init(paths: [String], changes: [RunFileChange], isComplete: Bool) {
        var files = Dictionary(paths.map { ($0, File(path: $0, change: nil)) }, uniquingKeysWith: { first, _ in first })
        for change in changes where change.kind == .deleted || change.kind == .renamed {
            if let old = change.oldPath { files[old] = nil }
        }
        for change in changes where change.kind != .deleted {
            files[change.path] = File(path: change.path, change: change)
        }
        self.files = files.values.sorted { $0.path < $1.path }
        changed = self.files.filter { $0.change != nil }
        unchanged = self.files.filter { $0.change == nil }
        self.isComplete = isComplete
    }
}

public enum RunFileContent: Sendable, Equatable {
    case text(String)
    case binary
    case tooLarge
    case missing
    /// The change does not fit the file that the host gave. The diff stays correct.
    case changeDoesNotFit

    init(_ json: RunJSON, change: RunFileChange?) {
        if json["binary"].bool == true {
            self = .binary
        } else if json["too_large"].bool == true {
            self = .tooLarge
        } else if let text = json["content"].string {
            guard let change else {
                self = .text(text)
                return
            }
            self = RunPatch.apply(change, to: text).map { .text($0) } ?? .changeDoesNotFit
        } else {
            self = .missing
        }
    }
}
