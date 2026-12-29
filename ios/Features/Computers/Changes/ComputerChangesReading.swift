import Foundation
import SkynetUI

struct ComputerChangedFile: Identifiable, Equatable, Sendable {
    enum Change: Equatable, Sendable { case added, edited, deleted, renamed }

    /// Why there are no lines to show.
    enum Note: Equatable, Sendable {
        case binary
        /// The tool on the computer reported no diff.
        case noDiff
        /// No tool of the chat reported the change, so nobody knows who made it.
        case duringTurn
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
    /// The number of changed files that the phone may not see: private files, and files outside the folder.
    var hidden: Int
    /// The computer has more changes than this list.
    var isCut: Bool
    /// The computer compared the folder before and after each turn. An older computer does not.
    var isCompared = false

    /// The text key that says which changes the list can miss.
    var limitsTextKey: String {
        if isCompared { return "mobile.computer_changes.compared" }
        return files.contains { $0.note == .duringTurn }
            ? "mobile.computer_changes.compared_partly" : "mobile.computer_changes.commands"
    }
}

struct ComputerFileDiff: Equatable, Sendable {
    var file: ComputerChangedFile
    /// The hunks of a unified diff, at most 256 KB.
    var text: String
    /// The diff goes on after `text`.
    var isCut: Bool

    /// The first line that the diff changes, in the new file. Nil when the diff has no such line.
    var firstChangedLine: Int? {
        var next = 0
        for row in UnifiedDiff(text).files.first?.rows ?? [] {
            switch row {
            case .hunk(let hunk): next = hunk.newStart
            case .line(let line) where line.kind == .context: next += 1
            // At a deletion this is the line that took its place.
            case .line: return next > 0 ? next : nil
            }
        }
        return nil
    }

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
    /// The key is closed, and this read may not ask the person. The phone keeps what it shows.
    case keyClosed
}

/// Reads the changes of one chat from the computer. Each error is a `ComputerChangesError`.
/// A read with `asks: false` never asks for Face ID. With a closed key it throws `keyClosed`.
protocol ComputerChangesReading: Sendable {
    func list(asks: Bool) async throws -> ComputerChangeList
    func diff(_ path: String, asks: Bool) async throws -> ComputerFileDiff
}
