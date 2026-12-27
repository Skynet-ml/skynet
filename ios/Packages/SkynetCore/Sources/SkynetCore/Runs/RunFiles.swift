import Foundation

/// The files of the best version: the repository at the run's fixed commit, with the version's changes.
public struct RunFiles: Sendable, Equatable {
    public struct File: Sendable, Equatable, Identifiable {
        public let path: String
        /// `nil` for a file that the version does not change.
        public let change: RunFileChange?
        public var id: String { path }
    }

    /// The files in path order, without the files that the version deletes.
    public let files: [File]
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
