import Foundation

/// Where crash reports go. It is nil when the build has no DSN, and then Sentry does not start.
struct TelemetryConfiguration: Equatable, Sendable {
    let dsn: String
    let environment: String

    init?(info: [String: Any]) {
        guard let dsn = info["SkynetSentryDSN"] as? String, !dsn.isEmpty,
              let environment = info["SkynetEnvironment"] as? String, !environment.isEmpty
        else { return nil }
        self.dsn = dsn
        self.environment = environment
    }

    /// A tester opens `skynet-ios-staging://test-crash` to check that Sentry shows readable symbols.
    func isTestCrash(_ url: URL) -> Bool {
        environment == "staging" && url.host() == "test-crash"
    }
}
