import Foundation
import Testing
@testable import Skynet

@Suite struct AppConfigurationTests {
    @Test func theInstalledVariantHasItsOwnHostAndScheme() {
        let configuration = AppConfiguration.current
        switch Bundle.main.bundleIdentifier {
        case "com.skynetml.ios":
            #expect(configuration.apiBaseURL.absoluteString == "https://api.skynetml.com")
            #expect(configuration.signInRedirect == "skynet-ios://link/callback")
            #expect(configuration.connectorReturn == "skynet-ios://connectors/callback")
        case "com.skynetml.ios.staging":
            #expect(configuration.apiBaseURL.absoluteString == "https://api-staging.skynetml.com")
            #expect(configuration.signInRedirect == "skynet-ios-staging://link/callback")
            #expect(configuration.connectorReturn == "skynet-ios-staging://connectors/callback")
        default:
            Issue.record("Unknown variant")
        }
    }

    @Test func missingValuesGiveNoConfiguration() {
        #expect(AppConfiguration(info: [:]) == nil)
        #expect(AppConfiguration(info: ["SkynetAPIHost": "", "SkynetURLScheme": "a"]) == nil)
    }
}
