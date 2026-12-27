import SkynetCore

// Keys of the text catalog. Views show them; tests check them without a screen.

extension RouteKind {
    var textKey: String {
        switch self {
        case .direct: "mobile.computer_connection.route.direct"
        case .privateNetwork: "mobile.computer_connection.route.private_network"
        case .server: "mobile.computer_connection.route.server"
        }
    }
}

extension RouteProblem {
    var textKey: String {
        switch self {
        case .noAnswer, .failure: "mobile.computer_connection.error.no_answer"
        case .wrongKey: "mobile.computer_connection.error.wrong_key"
        case .localAccessRefused: "mobile.computer_connection.error.local_access"
        case .serverNeeded: "mobile.computer_connection.error.server_needed"
        }
    }
}

extension RelayFailure {
    /// The text for a failure on any route. Only the direct route refuses with "server needed".
    var connectionTextKey: String {
        self == .refused(code: RoutedRelay.serverNeededCode) ? RouteProblem.serverNeeded.textKey : textKey
    }
}
