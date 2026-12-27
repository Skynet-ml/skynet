import Foundation
import Testing
@testable import Skynet

@Suite struct TelemetryConfigurationTests {
    private func configuration(_ environment: String) throws -> TelemetryConfiguration {
        let info = ["SkynetSentryDSN": "https://key@example.com/1", "SkynetEnvironment": environment]
        return try #require(TelemetryConfiguration(info: info))
    }

    @Test func crashReportsAreOffWithoutADSN() {
        #expect(TelemetryConfiguration(info: [:]) == nil)
        #expect(TelemetryConfiguration(info: ["SkynetSentryDSN": "", "SkynetEnvironment": "staging"]) == nil)
    }

    @Test func onlyTheStagingAppHasATestCrash() throws {
        let crash = try #require(URL(string: "skynet-ios-staging://test-crash"))
        let other = try #require(URL(string: "skynet-ios-staging://link/callback"))
        #expect(try configuration("staging").isTestCrash(crash))
        #expect(try !configuration("staging").isTestCrash(other))
        #expect(try !configuration("production").isTestCrash(crash))
    }
}
