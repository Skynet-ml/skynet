import Foundation

struct ComputerChangedFile: Identifiable, Equatable, Sendable {
    enum Change: Equatable, Sendable { case added, edited, deleted, renamed }

    /// Why there are no lines to show.
    enum Note: Equatable, Sendable {
        case binary
        /// The tool on the computer reported no diff.
        case noDiff
    }

    /// The path in the folder of the chat.
    let path: String
    var oldPath: String?
    var change: Change
    var added: Int
    var removed: Int
    var note: Note?

    var id: String { path }
}

struct ComputerChangeList: Equatable, Sendable {
    /// At most 300 files.
    var files: [ComputerChangedFile]
    /// All changed files that the phone may see.
    var fileCount: Int
    /// The number of changed files that the phone may not see: private files, and files outside the folder.
    var hidden: Int

    var isCut: Bool { files.count < fileCount }
}

struct ComputerFileDiff: Equatable, Sendable {
    var file: ComputerChangedFile
    /// The hunks of a unified diff, at most 160 KB.
    var text: String
    /// The diff goes on after `text`.
    var isCut: Bool

    /// The lines to show. A file from Windows has a return at the end of each line, and that is not a change.
    static func lines(of text: String) -> [String] {
        text.unicodeScalars.split(separator: "\n", omittingEmptySubsequences: false).map { line in
            String(line.last == "\r" ? line.dropLast() : line).replacing("\t", with: "    ")
        }
    }
}

enum ComputerChangesError: Error, Equatable {
    /// No answer came.
    case connectionLost
    /// The computer refused the command with this code.
    case refused(String)
    /// The person did not open the command key, so nothing was sent.
    case locked(UnlockFailure)
}

/// Reads the changes of one chat from the computer. Each error is a `ComputerChangesError`.
protocol ComputerChangesReading: Sendable {
    func list() async throws -> ComputerChangeList
    func diff(_ path: String) async throws -> ComputerFileDiff
}
