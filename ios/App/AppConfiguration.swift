import Foundation

/// The fixed values of the installed variant. `ios/project.yml` sets them in `Info.plist`.
struct AppConfiguration: Equatable, Sendable {
    let apiBaseURL: URL
    let urlScheme: String

    var signInRedirect: String { "\(urlScheme)://link/callback" }
    var connectorReturn: String { "\(urlScheme)://connectors/callback" }

    static let current: AppConfiguration = {
        guard let configuration = AppConfiguration(info: Bundle.main.infoDictionary ?? [:]) else {
            fatalError("Info.plist has no SkynetAPIHost or no SkynetURLScheme")
        }
        return configuration
    }()

    init?(info: [String: Any]) {
        guard let host = info["SkynetAPIHost"] as? String, !host.isEmpty,
              let scheme = info["SkynetURLScheme"] as? String, !scheme.isEmpty,
              let url = URL(string: "https://\(host)")
        else { return nil }
        apiBaseURL = url
        urlScheme = scheme
    }
}

extension Bundle {
    /// The version that a person sees, such as 1.2.0.
    var shortVersion: String { infoDictionary?["CFBundleShortVersionString"] as? String ?? "" }
}
