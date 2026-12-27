import Foundation
import Observation
import SkynetCore

/// The part of the relay that the connection screen uses.
protocol ComputerRouting: Sendable {
    func statuses() async -> AsyncStream<RouteStatus>
    func setOptions(isDirectOn: Bool, mayUseLocalNetwork: Bool) async
}

extension RoutedRelay: ComputerRouting {}

/// How the phone reaches one computer, and the switch for the direct route.
@MainActor
@Observable
final class ComputerConnectionModel {
    let computerID: String
    private(set) var status = RouteStatus()
    private(set) var isDirectOn: Bool
    /// True after the person read why iOS asks for the local network.
    private(set) var isLocalNetworkExplained: Bool

    @ObservationIgnored private let routes: any ComputerRouting
    @ObservationIgnored private let settings: any ComputerRouteSettings
    @ObservationIgnored private var change: Task<Void, Never>?

    init(computerID: String, routes: any ComputerRouting, settings: any ComputerRouteSettings) {
        self.computerID = computerID
        self.routes = routes
        self.settings = settings
        isDirectOn = settings.isDirectOn(computerID)
        isLocalNetworkExplained = settings.isLocalNetworkExplained
    }

    /// Follows the routes until the task of the caller ends.
    func run() async {
        for await status in await routes.statuses() {
            guard !Task.isCancelled else { return }
            self.status = status
        }
    }

    /// "Direct", "Private network" or "Through Skynet". Nothing while no route is open.
    var routeKey: String? { status.kind?.textKey }

    /// iOS asks at the first try, so the first try waits until the person read the sentence.
    var needsExplanation: Bool { isDirectOn && status.hasLocalAddress && !isLocalNetworkExplained }

    /// The last error of the direct route, or the error of all routes.
    var errorKey: String? {
        if isDirectOn, let problem = status.problem { return problem.textKey }
        switch status.state {
        case .waiting(let failure), .stopped(let failure): return failure.connectionTextKey
        case .connecting, .connected: return nil
        }
    }

    var showsOpenSettings: Bool { isDirectOn && status.problem == .localAccessRefused }

    func setDirect(_ isOn: Bool) {
        isDirectOn = isOn
        settings.setDirectOn(isOn, computerID)
        send()
    }

    /// The person read the sentence. The next step is the question of iOS.
    func continueToLocalNetwork() {
        isLocalNetworkExplained = true
        settings.isLocalNetworkExplained = true
        send()
    }

    /// Sends the newest values. One call waits for the one before it, so the last tap counts.
    private func send() {
        change = Task { [previous = change] in
            await previous?.value
            await routes.setOptions(isDirectOn: isDirectOn, mayUseLocalNetwork: isLocalNetworkExplained)
        }
    }
}
