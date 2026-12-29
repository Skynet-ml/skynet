import Foundation
import SkynetCore
import Testing

@testable import Skynet

actor FakeRouting: ComputerRouting {
    let stream = AsyncStream<RouteStatus>.makeStream()
    private(set) var options: [[Bool]] = []
    private var isSlow = false
    private var waiting: [CheckedContinuation<Void, Never>] = []

    func statuses() async -> AsyncStream<RouteStatus> { stream.stream }

    func setOptions(isDirectOn: Bool, mayUseLocalNetwork: Bool) async {
        if isSlow { await withCheckedContinuation { waiting.append($0) } }
        options.append([isDirectOn, mayUseLocalNetwork])
    }

    func hold() { isSlow = true }
    var isHolding: Bool { !waiting.isEmpty }
    func release() {
        isSlow = false
        for item in waiting { item.resume() }
        waiting = []
    }
}

@MainActor
struct ComputerConnectionModelTests {
    private let routes = FakeRouting()
    private let store: ComputerRouteStore
    private let name = "computer-routes-\(UUID().uuidString)"

    init() { store = ComputerRouteStore(defaults: UserDefaults(suiteName: name)!) }

    private func makeModel() -> ComputerConnectionModel {
        ComputerConnectionModel(computerID: "c1", routes: routes, settings: store)
    }

    private func status(
        _ state: RelayState = .connected, _ kind: RouteKind? = nil, _ problem: RouteProblem? = nil,
        hasLocal: Bool = false
    ) -> RouteStatus {
        var status = RouteStatus()
        (status.state, status.kind, status.problem, status.hasLocalAddress) = (state, kind, problem, hasLocal)
        return status
    }

    private func show(_ status: RouteStatus, _ model: ComputerConnectionModel) async {
        routes.stream.continuation.yield(status)
        await eventually("status") { model.status == status }
    }

    private func sent(_ expected: [[Bool]]) async {
        let end = ContinuousClock.now.advanced(by: .seconds(5))
        while await routes.options != expected, ContinuousClock.now < end {
            try? await Task.sleep(for: .milliseconds(1))
        }
        #expect(await routes.options == expected)
    }

    @Test func theRowNamesEachRoute() async {
        let model = makeModel()
        let task = Task { await model.run() }
        #expect(model.routeKey == nil)
        await show(status(.connected, .direct), model)
        #expect(model.routeKey == "mobile.computer_connection.route.direct")
        await show(status(.connected, .privateNetwork), model)
        #expect(model.routeKey == "mobile.computer_connection.route.private_network")
        await show(status(.connected, .server), model)
        #expect(model.routeKey == "mobile.computer_connection.route.server")
        await show(status(.connecting), model)
        #expect(model.routeKey == nil)
        task.cancel()
    }

    @Test func theSentenceComesBeforeTheFirstLocalTry() async {
        let model = makeModel()
        let task = Task { await model.run() }
        #expect(!model.needsExplanation)
        await show(status(.connected, .server, hasLocal: true), model)
        #expect(model.needsExplanation)
        #expect(await routes.options.isEmpty)
        model.continueToLocalNetwork()
        #expect(!model.needsExplanation)
        await sent([[true, true]])
        // The next start of the app does not ask again.
        #expect(makeModel().isLocalNetworkExplained)
        task.cancel()
    }

    @Test func theSwitchIsForOneComputerAndStays() async {
        let model = makeModel()
        #expect(model.isDirectOn)
        model.setDirect(false)
        await sent([[false, false]])
        #expect(!makeModel().isDirectOn)
        #expect(store.isDirectOn("c2"))
        model.setDirect(true)
        #expect(makeModel().isDirectOn)
    }

    @Test func theLastTapCounts() async {
        let model = makeModel()
        await routes.hold()
        model.setDirect(false)
        while await !routes.isHolding { await Task.yield() }
        model.setDirect(true)
        model.setDirect(false)
        model.setDirect(true)
        await routes.release()
        await sent([[false, false], [true, false], [true, false], [true, false]])
    }

    @Test func refusedAccessShowsOpenSettings() async {
        let model = makeModel()
        let task = Task { await model.run() }
        await show(status(.connected, .server, .localAccessRefused, hasLocal: true), model)
        #expect(model.errorKey == "mobile.computer_connection.error.local_access")
        #expect(model.showsOpenSettings)
        #expect(model.routeKey == "mobile.computer_connection.route.server")
        model.setDirect(false)
        #expect(!model.showsOpenSettings)
        #expect(model.errorKey == nil)
        task.cancel()
    }

    @Test func eachErrorHasItsText() async {
        let model = makeModel()
        let task = Task { await model.run() }
        await show(status(.connected, .server, .wrongKey), model)
        #expect(model.errorKey == "mobile.computer_connection.error.wrong_key")
        await show(status(.connected, .server, .noAnswer), model)
        #expect(model.errorKey == "mobile.computer_connection.error.no_answer")
        await show(status(.waiting(.unreachable), nil, .serverNeeded), model)
        #expect(model.errorKey == "mobile.computer_connection.error.server_needed")
        await show(status(.stopped(.removed)), model)
        #expect(model.errorKey == "mobile.computers.error.removed")
        // The two reasons of the same code need two texts.
        let code = RoutedRelay.serverNeededCode
        #expect(RelayFailure.refused(code: code).textKey == "mobile.computer_connection.error.server_needed")
        #expect(
            RelayFailure.refused(code: code, reason: RoutedRelay.consentReason).textKey
                == "mobile.computer_connection.error.consent_server")
        task.cancel()
    }

    @Test func theRoutesStayAndGoWithThePairing() throws {
        var record = RouteRecord()
        let address = try #require(ComputerAddress(host: "192.168.1.5", port: 47100))
        record.access = DirectAccess(addresses: [address], keyHash: Data([1]))
        record.lastGood = ["wifi": address]
        store.save(record, "c1")
        store.save(record, "c2")
        store.setDirectOn(false, "c1")
        #expect(ComputerRouteStore(defaults: UserDefaults(suiteName: name)!).record("c1") == record)
        store.delete("c1")
        #expect(store.record("c1") == RouteRecord())
        #expect(store.isDirectOn("c1"))
        #expect(store.record("c2") == record)
        store.deleteAll()
        #expect(store.record("c2") == RouteRecord())
    }
}
