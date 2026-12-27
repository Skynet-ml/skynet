import Foundation

/// A file name in a chat or a diff, with its line: `src/main.py:12`, `src/main.py:12:5` or `src/main.py#L12`.
struct ComputerFileReference: Equatable, Sendable {
    let path: String
    let line: Int?

    /// Gives nil for a text that names no file below the folder: a web address, a full path or a path with `..`.
    /// A single word such as `Makefile` is a file only with `./` before it.
    init?(_ text: String) {
        guard let match = text.wholeMatch(of: /(.+?)(?:#L([0-9]{1,9})(?:-L?[0-9]+)?|:([0-9]{1,9})(?::[0-9]+)?)?/) else {
            return nil
        }
        // A program on Windows writes `src\main.py`.
        var path = match.1.replacing("\\", with: "/")
        let isMarked = path.hasPrefix("./")
        while path.hasPrefix("./") { path.removeFirst(2) }
        let names = path.split(separator: "/", omittingEmptySubsequences: false)
        let isPlain = names.allSatisfy { !$0.isEmpty && $0 != "." && $0 != ".." }
            && !path.contains(":") && !path.hasPrefix("~")
        guard isPlain, isMarked || path.contains("/") || path.contains(".") else { return nil }
        self.path = String(path)
        line = (match.2 ?? match.3).flatMap { Int($0) }.flatMap { $0 > 0 ? $0 : nil }
    }
}
