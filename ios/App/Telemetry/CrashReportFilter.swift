import Foundation

/// The parts of a crash report that may leave the phone.
///
/// These are allowlists. A pattern can find a token or an email, but it cannot find a prompt, so free text never
/// leaves the phone. A crash text is free text too: Swift puts the message of `fatalError` in it.
enum CrashReportFilter {
    private static let contextKeys: [String: Set<String>] = [
        "app": ["app_identifier", "app_version", "app_build", "build_type"],
        "device": ["family", "model", "model_id", "arch", "simulator", "memory_size", "free_memory"],
        "os": ["name", "version", "build", "kernel_version"],
    ]

    static func contexts(_ contexts: [String: [String: Any]]) -> [String: [String: Any]] {
        var kept: [String: [String: Any]] = [:]
        for (name, values) in contexts {
            guard let keys = contextKeys[name] else { continue }
            kept[name] = values.filter { keys.contains($0.key) }
        }
        return kept
    }

    /// Returns a type name such as `EXC_BREAKPOINT`. Code can put any text in the name of an `NSException`, so a
    /// name with a space, a digit or punctuation becomes `Crash`.
    static func typeName(_ name: String?) -> String {
        guard let name, name.count <= 64, name.wholeMatch(of: /[A-Za-z_]+/) != nil else { return "Crash" }
        return name
    }
}
