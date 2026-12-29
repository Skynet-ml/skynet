import Foundation

/// Makes a file name that the computer accepts. It refuses a path, a name with hidden characters, and a name
/// that Windows cannot store.
enum ComputerAttachmentName {
    private static let maxLength = 255

    static func safe(_ name: String) -> String {
        var scalars = String.UnicodeScalarView()
        for scalar in name.precomposedStringWithCanonicalMapping.unicodeScalars {
            switch scalar.properties.generalCategory {
            // The name of a screenshot has a narrow space before "PM".
            case .spaceSeparator: scalars.append(" ")
            case .control, .format, .lineSeparator, .paragraphSeparator: continue
            default:
                if scalar.properties.isDefaultIgnorableCodePoint || scalar == "\u{2800}" { continue }
                scalars.append(#"/\:*?"<>|"#.unicodeScalars.contains(scalar) ? "_" : scalar)
            }
        }
        var safe = trimmed(String(scalars))
        if isReserved(safe) { safe = "_" + safe }
        if safe.isEmpty { return "file" }
        return safe.unicodeScalars.count <= maxLength ? safe : shortened(safe)
    }

    /// A media type in the form of the protocol. The computer finds the real type from the content.
    static func safeType(_ type: String) -> String {
        let type = type.lowercased()
        let isValid = type.wholeMatch(of: /[a-z0-9.+\-]{1,64}\/[a-z0-9.+\-]{1,64}/) != nil
        return isValid ? type : "application/octet-stream"
    }

    private static func trimmed(_ name: String) -> String {
        var name = Substring(name).drop { $0 == " " }
        while let last = name.last, last == " " || last == "." { name.removeLast() }
        return String(name)
    }

    private static func isReserved(_ name: String) -> Bool {
        let stem = name.prefix { $0 != "." }.trimmingCharacters(in: .whitespaces)
        return stem.uppercased().wholeMatch(of: /CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(COM|LPT)[0-9¹²³]/) != nil
    }

    /// Keeps the type at the end of a long name.
    private static func shortened(_ name: String) -> String {
        let suffix = (name as NSString).pathExtension
        let end = suffix.isEmpty || suffix.unicodeScalars.count > 16 ? "" : "." + suffix
        let start = String(name.unicodeScalars.prefix(maxLength - end.unicodeScalars.count))
        return trimmed(start) + end
    }
}
