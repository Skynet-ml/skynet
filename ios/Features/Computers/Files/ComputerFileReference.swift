import Foundation
import SkynetUI

/// A file name in a chat or a diff, with its line: `src/main.py:12`, `src/main.py:12:5` or `src/main.py#L12`.
struct ComputerFileReference: Equatable, Sendable {
    /// The path in the approved folder.
    let path: String
    let line: Int?
    /// The text names a folder too, and not only a file.
    private let hasFolder: Bool

    /// Reads a path that starts in `folder`, which is a folder below the approved folder.
    ///
    /// Gives nil for a text that names no file: a web address, a full path, or a path that leaves the approved
    /// folder. A single word such as `Makefile` is a file only with `./` before it.
    init?(_ text: String, below folder: String = "") {
        guard let match = text.wholeMatch(of: /(.+?)(?:#L([0-9]{1,9})(?:-L?[0-9]+)?|:([0-9]{1,9})(?::[0-9]+)?)?/) else {
            return nil
        }
        // A program on Windows writes `src\main.py`.
        var path = match.1.replacing("\\", with: "/")
        let isMarked = path.hasPrefix("./")
        while path.hasPrefix("./") { path.removeFirst(2) }
        let names = path.split(separator: "/", omittingEmptySubsequences: false)
        hasFolder = names.count > 1
        guard !names.contains(""), names.last != ".", names.last != "..", !path.contains(":"), !path.hasPrefix("~"),
            isMarked || hasFolder || path.contains(".")
        else { return nil }
        var steps = folder.split(separator: "/")
        for name in names where name != "." {
            if name != ".." {
                steps.append(Substring(name))
            } else if steps.popLast() == nil {
                return nil
            }
        }
        self.path = steps.joined(separator: "/")
        line = (match.2 ?? match.3).flatMap { Int($0) }.flatMap { $0 > 0 ? $0 : nil }
    }
}

extension ComputerFileReference {
    private static let mostNames = 8

    /// The files that a block of an answer names, each one time. A web link is no file. The paths start in
    /// `folder`, the folder of the chat below the approved folder.
    static func names(in block: MarkdownBlock, below folder: String) -> [String] {
        var names: [String] = []
        for run in texts(in: block).flatMap(\.runs) where run.link == nil {
            let isCode = run.style.contains(.code)
            for word in isCode ? [run.text] : run.text.split(whereSeparator: \.isWhitespace).map(String.init) {
                let name = isCode ? word : word.trimmingCharacters(in: CharacterSet(charactersIn: "()[]{}<>\"',.;:!?"))
                guard isName(name, inCode: isCode, below: folder), !names.contains(name) else { continue }
                names.append(name)
                if names.count == mostNames { return names }
            }
        }
        return names
    }

    /// Other text needs a folder and an ending, because `and/or` and `e.g` are no files.
    private static func isName(_ text: String, inCode: Bool, below folder: String) -> Bool {
        guard !text.contains(where: \.isWhitespace), let file = ComputerFileReference(text, below: folder) else {
            return false
        }
        let hasEnding = file.path.firstMatch(of: /\.[A-Za-z][A-Za-z0-9]{0,9}$/) != nil
        return inCode ? hasEnding || file.hasFolder : hasEnding && file.hasFolder
    }

    private static func texts(in block: MarkdownBlock) -> [InlineText] {
        switch block.content {
        case .heading(_, let text), .paragraph(let text): [text]
        case .listItem(let item): item.blocks.flatMap(texts)
        case .quote(let blocks): blocks.flatMap(texts)
        case .table(let table): table.header + table.rows.flatMap { $0 }
        case .code, .rule: []
        }
    }
}
