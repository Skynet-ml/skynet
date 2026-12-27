import Foundation

enum ComputerGitBranchName {
    /// Refuses the names that Git refuses, and hidden characters. The computer checks again.
    static func isValid(_ name: String) -> Bool {
        guard !name.isEmpty, name != "@", name != "HEAD", !name.hasPrefix("-"), !name.hasSuffix("."),
            !name.contains(".."), !name.contains("@{"),
            // A mark in the shown name means that the person cannot see the whole name.
            !ComputerGitText.code(name).contains("\u{FFFD}"),
            !name.contains(where: { " ~^:?*[\\".contains($0) })
        else { return false }
        return name.split(separator: "/", omittingEmptySubsequences: false).allSatisfy {
            !$0.isEmpty && !$0.hasPrefix(".") && !$0.hasSuffix(".lock")
        }
    }

    /// A name from the title of the chat that no known branch has.
    static func suggestion(for title: String, existing: [String]) -> String {
        let words = title.lowercased().split { !($0.isASCII && ($0.isLetter || $0.isNumber)) }
        var slug = ""
        for word in words.prefix(6) where slug.count + word.count < 40 { slug += (slug.isEmpty ? "" : "-") + word }
        let name = "skynet/" + (slug.isEmpty ? "changes" : slug)
        // Some computers treat names that differ only in letter case as one name.
        let taken = Set(existing.map { $0.lowercased() })
        guard taken.contains(name) else { return name }
        var number = 2
        while taken.contains("\(name)-\(number)") { number += 1 }
        return "\(name)-\(number)"
    }
}
