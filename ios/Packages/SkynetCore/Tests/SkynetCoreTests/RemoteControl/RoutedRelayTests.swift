import Foundation
import Testing

@testable import SkynetCore

/// One computer with a server route and two direct addresses.
struct RoutedRelayTests {
    static let wifi = RouteChooserTests.home
    static let tailscale = RouteChooserTests.tailscale

    let home = FakeHome()
    let clock = RelayManualClock()
    let saved = Saved()

    private func makeRelay(
        _ addresses: [ComputerAddress] = [wifi], isDirectOn: Bool = true, mayUseLocalNetwork: Bool = true,
        readAccess: (@Sendable (any ComputerRelay) async throws -> DirectAccess)? = nil
    ) -> RoutedRelay {
        let access = DirectAccess(addresses: addresses, keyHash: FakeHome.keyHash)
        var record = RouteRecord()
        record.access = access
        let setup = RouteSetup(
            server: FakeServerRoute(home: home),
            makeDirect: { [home, clock] address, keyHash in
                DirectRoute(
                    socket: FakeSocket(home: home, address: address), keyHash: keyHash,
                    identity: DirectIdentity(computerID: "c1", phoneID: "p1") { $0 }, clock: clock)
            },
            makeSession: { [home] in home.makeSession() },
            readAccess: readAccess ?? { _ in access },
            save: { [saved] in saved.add($0) })
        return RoutedRelay(
            setup: setup, record: record, isDirectOn: isDirectOn, mayUseLocalNetwork: mayUseLocalNetwork,
            clock: clock, random: { 0 })
    }

    private func follow(_ relay: RoutedRelay, _ topic: String = "chat") async -> TopicReader {
        TopicReader(await relay.follow(topic) {
            RelayCommand(type: "follow", body: Data("\(topic)@\($0 ?? "")".utf8))
        })
    }

    private func status(_ relay: RoutedRelay) async -> RouteStatus {
        for await status in await relay.statuses() { return status }
        return RouteStatus()
    }

    private func reaches(
        _ kind: RouteKind?, _ relay: RoutedRelay, sourceLocation: SourceLocation = #_sourceLocation
    ) async {
        await eventually("route \(String(describing: kind))", sourceLocation: sourceLocation) {
            await status(relay).kind == kind
        }
    }

    /// Moves the time when a sleeper with this delay exists.
    private func pass(_ delay: Duration, sourceLocation: SourceLocation = #_sourceLocation) async {
        await eventually("wait of \(delay)", sourceLocation: sourceLocation) { clock.delays.contains(delay) }
        clock.advance(by: delay)
    }

    /// Lets the server route work alone, then lets the direct route open at the next test.
    private func startOnServer(_ relay: RoutedRelay) async {
        home.set(Self.wifi.host, .silent)
        await relay.start()
        await reaches(.server, relay)
        await pass(.seconds(2))
        await eventually("next test") { clock.delays.contains(.seconds(60)) }
    }

    private func command(_ id: String) -> RelayCommand { RelayCommand(id: id, type: "approve", body: Data()) }

    // MARK: Choice

    @Test func theDirectRouteWinsAndTheServerCloses() async {
        let relay = makeRelay()
        await relay.start()
        await reaches(.direct, relay)
        await eventually("one route") { home.openRoutes == [Self.wifi.host] }
        #expect(await status(relay).state == .connected)
        #expect(home.notes.contains("try server"))
        await relay.stop()
        await eventually("closed") { home.openRoutes.isEmpty }
    }

    @Test func aPersonNeverWaitsForALocalFailure() async {
        home.set(Self.wifi.host, .silent)
        let relay = makeRelay()
        await relay.start()
        // The clock does not move, so the local try still runs.
        await reaches(.server, relay)
        #expect(clock.delays.contains(.seconds(2)))
        await relay.stop()
    }

    @Test func eachAddressGetsTwoSecondsInOrder() async {
        home.set(Self.wifi.host, .silent)
        let relay = makeRelay([Self.tailscale, Self.wifi])
        await relay.start()
        await eventually("first try") { home.notes.contains("try \(Self.wifi.host)") }
        await pass(.seconds(2))
        await reaches(.privateNetwork, relay)
        #expect(home.notes.filter { $0.hasPrefix("try 1") }
            == ["try \(Self.wifi.host)", "try \(Self.tailscale.host)"])
        await relay.stop()
    }

    @Test func theServerRouteTestsTheDirectRouteAfter60Seconds() async {
        let relay = makeRelay()
        await startOnServer(relay)
        #expect(await status(relay).problem == .noAnswer)
        home.set(Self.wifi.host, .works)
        await pass(.seconds(60))
        await reaches(.direct, relay)
        #expect(await status(relay).problem == nil)
        await relay.stop()
    }

    @Test func anotherKeyIsRefusedAndTheServerRouteStays() async {
        home.set(Self.wifi.host, .wrongKey)
        let relay = makeRelay()
        await relay.start()
        await reaches(.server, relay)
        await eventually("problem") { await status(relay).problem == .wrongKey }
        #expect(!home.notes.contains("open \(Self.wifi.host)"))
        await relay.stop()
    }

    /// Starts with a phone that gives no access, and waits until the first tries are over.
    private func startWithoutAccess(_ relay: RoutedRelay) async {
        home.set(Self.wifi.host, .accessRefused)
        await relay.start()
        await reaches(.server, relay)
        await eventually("tries are over") { clock.delays.contains(.seconds(60)) }
    }

    /// The question stays open during more tries, with the app inactive.
    private func leaveTheQuestionOpen(_ relay: RoutedRelay) async {
        await relay.setAppActive(false)
        for number in 2...3 {
            await pass(.seconds(60))
            await eventually("try \(number)") { home.count("try \(Self.wifi.host)") == number }
            await eventually("try is over") { clock.delays.contains(.seconds(60)) }
            #expect(await status(relay).problem == nil)
        }
    }

    @Test func afterAllowTheDirectRouteIsTriedAtOnce() async {
        let relay = makeRelay()
        await startWithoutAccess(relay)
        #expect(await status(relay).problem == nil)
        await leaveTheQuestionOpen(relay)
        home.set(Self.wifi.host, .works)
        // The clock does not move from here.
        await relay.setAppActive(true)
        await reaches(.direct, relay)
        #expect(await status(relay).problem == nil)
        await relay.stop()
    }

    @Test func aRefusedQuestionShowsAfterTheAppIsActiveAgain() async {
        let relay = makeRelay()
        await startWithoutAccess(relay)
        await leaveTheQuestionOpen(relay)
        await relay.setAppActive(true)
        await eventually("refused") { await status(relay).problem == .localAccessRefused }
        #expect(await status(relay).kind == .server)
        // The person allows it in Settings and comes back.
        await relay.setAppActive(false)
        await relay.enterBackground()
        home.set(Self.wifi.host, .works)
        await relay.setAppActive(true)
        await reaches(.direct, relay)
        #expect(await status(relay).problem == nil)
        await relay.stop()
    }

    @Test func aSecondStartOrAddressIsNotAnAnswer() async {
        home.set(RouteChooserTests.office.host, .accessRefused)
        let relay = makeRelay([Self.wifi, RouteChooserTests.office])
        await startWithoutAccess(relay)
        #expect(await status(relay).problem == nil)
        // A screen can call `start` just before the question opens.
        await relay.start()
        await eventually("both again") { home.count("try \(RouteChooserTests.office.host)") == 2 }
        await eventually("tries are over") { clock.delays.contains(.seconds(60)) }
        #expect(await status(relay).problem == nil)
        await relay.stop()
    }

    @Test func anOldRefusalWithNoQuestionShowsAtTheNextTest() async {
        let relay = makeRelay()
        await startWithoutAccess(relay)
        #expect(await status(relay).problem == nil)
        await pass(.seconds(60))
        await eventually("refused") { await status(relay).problem == .localAccessRefused }
        await relay.stop()
    }

    @Test func aPrivateNetworkDoesNotHideTheMissingAccess() async {
        home.set(Self.tailscale.host, .silent)
        let relay = makeRelay([Self.wifi, Self.tailscale])
        home.set(Self.wifi.host, .accessRefused)
        await relay.start()
        await reaches(.server, relay)
        await eventually("private try") { home.count("try \(Self.tailscale.host)") == 1 }
        await relay.setAppActive(false)
        await relay.setAppActive(true)
        await eventually("refused") { await status(relay).problem == .localAccessRefused }
        await eventually("private try") { home.count("try \(Self.tailscale.host)") == 2 }
        await pass(.seconds(2))
        await eventually("tries are over") { clock.delays.contains(.seconds(60)) }
        #expect(await status(relay).problem == .localAccessRefused)
        await relay.stop()
    }

    @Test func aTryWithNoAnswerDuringAQuestionIsNoProblem() async {
        home.set(Self.wifi.host, .silent)
        let relay = makeRelay()
        await relay.start()
        await reaches(.server, relay)
        await relay.setAppActive(false)
        await pass(.seconds(2))
        await eventually("tries are over") { clock.delays.contains(.seconds(60)) }
        #expect(await status(relay).problem == nil)
        home.set(Self.wifi.host, .works)
        await relay.setAppActive(true)
        await reaches(.direct, relay)
        await relay.stop()
    }

    @Test func anActiveAppStartsNoRelayThatIsStopped() async {
        let relay = makeRelay()
        await relay.setAppActive(false)
        await relay.setAppActive(true)
        #expect(home.notes.isEmpty)
        await relay.start()
        await reaches(.direct, relay)
        await relay.stop()
    }

    @Test func aLateListOfAnOldRouteIsNotKept() async {
        let gate = AsyncStream<Void>.makeStream()
        let calls = Saved()
        let relay = makeRelay(readAccess: { _ in
            // Only the first call, over the server route, waits.
            guard calls.last != nil else {
                calls.add(RouteRecord())
                for await _ in gate.stream { break }
                calls.add(RouteRecord())
                return DirectAccess(addresses: [Self.tailscale], keyHash: Data())
            }
            return DirectAccess(addresses: [Self.wifi], keyHash: FakeHome.keyHash)
        })
        await startOnServer(relay)
        await eventually("asked") { calls.last != nil }
        home.set(Self.wifi.host, .works)
        await relay.start()
        await reaches(.direct, relay)
        gate.continuation.yield()
        await eventually("late answer") { calls.count == 2 }
        await eventually("one route") { home.openRoutes == [Self.wifi.host] }
        #expect(saved.last == nil)
        #expect(await status(relay).kind == .direct)
        await relay.stop()
    }

    @Test func noLocalAddressIsTriedBeforeTheSentence() async {
        let relay = makeRelay([Self.wifi, Self.tailscale], mayUseLocalNetwork: false)
        await relay.start()
        // A private network needs no local network access.
        await reaches(.privateNetwork, relay)
        #expect(await status(relay).hasLocalAddress)
        #expect(!home.notes.contains("try \(Self.wifi.host)"))
        await relay.stop()
    }

    @Test func theDirectRouteWorksWhileTheServerIsDown() async throws {
        home.serverFailure = .unreachable
        let relay = makeRelay()
        let reader = await follow(relay)
        await relay.start()
        await reaches(.direct, relay)
        #expect(try await relay.send(command("a")) == Data("result 1".utf8))
        home.write("one")
        await eventually("event") { reader.texts.last?.contains("one") == true }
        await relay.stop()
    }

    @Test func withNoRouteTheStatusNamesTheFailureAfterTheLocalTry() async {
        home.serverFailure = .offline
        home.set(Self.wifi.host, .silent)
        let relay = makeRelay()
        await relay.start()
        await eventually("server failed") { clock.delays.contains(.seconds(1)) }
        #expect(await status(relay).state == .connecting)
        clock.advance(by: .milliseconds(500))
        await pass(.milliseconds(1500))
        await eventually("failure") { await status(relay).state == .waiting(.offline) }
        await #expect(throws: RelayFailure.offline) { try await relay.send(command("a")) }
        await relay.stop()
    }

    @Test func onlyTheServerCanEndThePairing() async {
        home.serverFailure = .removed
        home.set(Self.wifi.host, .silent)
        let relay = makeRelay()
        let reader = await follow(relay)
        await relay.start()
        await eventually("stopped") { await status(relay).state == .stopped(.removed) }
        await eventually("topic ends") { reader.failure == .removed }
        await eventually("closed") { home.openRoutes.isEmpty }
        await #expect(throws: RelayFailure.removed) { try await relay.send(command("a")) }
        await relay.stop()
    }

    // MARK: Moves

    @Test func movesInTheMiddleOfATurnLoseAndRepeatNothing() async {
        let relay = makeRelay()
        let reader = await follow(relay)
        await startOnServer(relay)
        await eventually("snapshot") { reader.texts == ["[]"] }
        var expected = ["[]"]
        var number = 0
        func write(_ count: Int) {
            for _ in 0..<count {
                home.write("\(number)")
                expected.append("\(number)")
                number += 1
            }
        }
        write(3)
        await eventually("start") { reader.texts.count == 4 }
        for _ in 0..<4 {
            write(20)
            home.set(Self.wifi.host, .works)
            await relay.start()
            write(20)
            await reaches(.direct, relay)
            write(20)
            // The local network goes away. The server route opens again.
            home.set(Self.wifi.host, .silent)
            home.drop(Self.wifi.host)
            write(20)
            await reaches(.server, relay)
            write(20)
        }
        await eventually("all events") { reader.texts.count >= expected.count }
        #expect(reader.texts == expected)
        #expect(home.faults.isEmpty)
        await relay.stop()
    }

    @Test func theNewRouteFollowsBeforeTheOldOneCloses() async throws {
        let relay = makeRelay()
        let reader = await follow(relay)
        home.write("0")
        await startOnServer(relay)
        await eventually("snapshot") { reader.texts == ["[0]"] }
        home.losesAnswers = ["server"]
        let answer = Task { try await relay.send(command("a")) }
        await eventually("on the way") { home.arrivals == ["server a"] }
        home.set(Self.wifi.host, .works)
        await relay.start()
        await eventually("continues") { home.notes.contains("follow \(Self.wifi.host) 0") }
        #expect(home.openRoutes == ["server", Self.wifi.host])
        // The old route never answers, so the command goes out again with the same id.
        await pass(.seconds(5))
        #expect(try await answer.value == Data("result 1".utf8))
        #expect(home.arrivals == ["server a", "\(Self.wifi.host) a"])
        #expect(home.runs == ["a"])
        await eventually("one route") { home.openRoutes == [Self.wifi.host] }
        await relay.stop()
    }

    @Test func aCommandDuringALossRunsOneTime() async throws {
        let relay = makeRelay()
        await relay.start()
        await reaches(.direct, relay)
        home.losesAnswers = [Self.wifi.host]
        let answer = Task { try await relay.send(command("a")) }
        await eventually("on the way") { home.runs == ["a"] }
        home.set(Self.wifi.host, .silent)
        home.drop(Self.wifi.host)
        #expect(try await answer.value == Data("result 1".utf8))
        #expect(home.arrivals == ["\(Self.wifi.host) a", "server a"])
        #expect(home.runs == ["a"])
        #expect(home.faults.isEmpty)
        await relay.stop()
    }

    @Test func aCommandGoesOverOneRouteOnly() async throws {
        let relay = makeRelay()
        await startOnServer(relay)
        home.set(Self.wifi.host, .works)
        await relay.start()
        let ids = (0..<40).map { "c\($0)" }
        try await withThrowingTaskGroup(of: Data.self) { group in
            for id in ids { group.addTask { try await relay.send(command(id)) } }
            for try await _ in group {}
        }
        #expect(home.runs.sorted() == ids.sorted())
        #expect(home.arrivals.count == ids.count)
        #expect(home.faults.isEmpty)
        await relay.stop()
    }

    @Test func aCommandWithNoNewRouteReportsALostAnswer() async {
        let relay = makeRelay([])
        await relay.start()
        await reaches(.server, relay)
        home.losesAnswers = ["server"]
        let answer = Task { try await relay.send(command("a")) }
        await eventually("on the way") { home.runs == ["a"] }
        home.serverFailure = .offline
        home.drop("server")
        // The client keeps the session until the next try says that the computer is offline.
        await pass(.seconds(1))
        await #expect(throws: RelayFailure.answerLost) { try await answer.value }
        await relay.stop()
    }

    @Test func aCommandEndsAfterItsTime() async {
        let relay = makeRelay([])
        await relay.start()
        await reaches(.server, relay)
        home.losesAnswers = ["server"]
        let answer = Task { try await relay.send(command("a"), timeout: .seconds(20)) }
        await pass(.seconds(20))
        await #expect(throws: RelayFailure.answerLost) { try await answer.value }
        #expect(home.arrivals == ["server a"])
        await relay.stop()
    }

    @Test func aRefusalOfTheComputerIsNotRepeated() async {
        home.refusal = { _, command in command.type == "approve" ? .refused(code: "not_allowed") : nil }
        let relay = makeRelay()
        await relay.start()
        await reaches(.direct, relay)
        await #expect(throws: RelayFailure.refused(code: "not_allowed")) { try await relay.send(command("a")) }
        #expect(await status(relay).kind == .direct)
        await relay.stop()
    }

    @Test func aComputerWithNoListMovesToTheServer() async {
        home.refusal = { route, _ in route == "server" ? nil : .refused(code: RoutedRelay.serverNeededCode) }
        let relay = makeRelay()
        let reader = await follow(relay)
        await relay.start()
        await eventually("problem") { await status(relay).problem == .serverNeeded }
        await reaches(.server, relay)
        home.write("a")
        await eventually("events go on") { reader.texts.last?.contains("a") == true }
        #expect(reader.failure == nil)
        await relay.stop()
    }

    @Test func aNetworkThatComesAndGoesEndsOnOneRoute() async {
        let relay = makeRelay([Self.wifi, Self.tailscale])
        let reader = await follow(relay)
        await relay.start()
        for number in 0..<60 {
            await relay.networkChanged(to: number.isMultiple(of: 2) ? "wifi" : nil)
            home.write("\(number)")
            if number.isMultiple(of: 7) { home.drop(Self.wifi.host) }
            if number.isMultiple(of: 5) { home.drop("server") }
        }
        await relay.start()
        await eventually("a route") { await status(relay).state == .connected }
        home.write("end")
        await eventually("end") { reader.texts.last?.hasSuffix("end") == true }
        let numbers = reader.texts.joined(separator: ",")
            .filter { !"[]".contains($0) }.split(separator: ",").map(String.init)
        // A snapshot can replace the start, but nothing is missing and nothing comes two times.
        #expect(numbers == (0..<60).map(String.init) + ["end"])
        #expect(home.faults.isEmpty)
        await eventually("one route") { home.openRoutes.count == 1 }
        await relay.stop()
        await eventually("closed") { home.openRoutes.isEmpty }
    }

    @Test func theBackgroundClosesTheLocalSocketAndTheAppContinues() async {
        let relay = makeRelay()
        let reader = await follow(relay)
        home.write("0")
        await relay.start()
        await reaches(.direct, relay)
        await eventually("snapshot") { reader.texts == ["[0]"] }
        await relay.enterBackground()
        await eventually("closed") { home.openRoutes.isEmpty }
        home.write("1")
        await relay.start()
        await eventually("continues") { reader.texts == ["[0]", "1"] }
        await relay.stop()
    }

    @Test func stopDuringAMoveLeavesNothingOpen() async {
        for _ in 0..<20 {
            let relay = makeRelay()
            let reader = await follow(relay)
            await relay.start()
            let answer = Task { try? await relay.send(command(UUID().uuidString)) }
            await Task.yield()
            await relay.stop()
            _ = await answer.value
            await eventually("ends") { reader.isDone }
            await eventually("closed") { home.openRoutes.isEmpty }
        }
        await eventually("no timer") { clock.delays.isEmpty }
    }

    @Test func aStartAfterAStopConnectsAgain() async {
        let relay = makeRelay()
        await relay.start()
        await reaches(.direct, relay)
        await relay.stop()
        await relay.start()
        await reaches(.direct, relay)
        await relay.stop()
    }

    // MARK: Settings

    @Test func theSwitchTurnsTheDirectRouteOffAndOn() async {
        let relay = makeRelay()
        await relay.start()
        await reaches(.direct, relay)
        await relay.setOptions(isDirectOn: false, mayUseLocalNetwork: true)
        await reaches(.server, relay)
        await eventually("one route") { home.openRoutes == ["server"] }
        await relay.setOptions(isDirectOn: true, mayUseLocalNetwork: true)
        await reaches(.direct, relay)
        await relay.stop()
    }

    @Test func theFirstConnectionLearnsTheAddresses() async {
        let relay = makeRelay([], readAccess: { _ in
            DirectAccess(addresses: [Self.wifi], keyHash: FakeHome.keyHash)
        })
        await relay.networkChanged(to: "wifi")
        await relay.start()
        await reaches(.direct, relay)
        #expect(saved.last?.access?.addresses == [Self.wifi])
        #expect(saved.last?.lastGood == ["wifi": Self.wifi])
        await relay.stop()
    }

    @Test func aComputerThatDoesNotAllowItLosesItsAddresses() async {
        home.set(Self.wifi.host, .silent)
        let relay = makeRelay(readAccess: { _ in throw RelayFailure.refused(code: "not_allowed") })
        await relay.start()
        await reaches(.server, relay)
        await eventually("forgotten") { saved.last.map { $0.access == nil } ?? false }
        #expect(await status(relay).hasLocalAddress == false)
        await relay.stop()
    }

    @Test func aRecordWithAPublicAddressIsNotRead() throws {
        var record = RouteRecord()
        record.access = DirectAccess(addresses: [Self.wifi], keyHash: FakeHome.keyHash)
        record.lastGood = ["wifi": Self.wifi]
        let data = try JSONEncoder().encode(record)
        #expect(try JSONDecoder().decode(RouteRecord.self, from: data) == record)
        let text = String(decoding: data, as: UTF8.self).replacingOccurrences(of: "192.168.1.5", with: "8.8.8.8")
        #expect(throws: DecodingError.self) { try JSONDecoder().decode(RouteRecord.self, from: Data(text.utf8)) }
    }
}

final class Saved: @unchecked Sendable {
    private let lock = NSLock()
    private var records: [RouteRecord] = []

    var last: RouteRecord? { lock.withLock { records.last } }
    var count: Int { lock.withLock { records.count } }
    func add(_ record: RouteRecord) { lock.withLock { records.append(record) } }
}

/// Reads a topic: a snapshot is in brackets.
final class TopicReader: @unchecked Sendable {
    private let lock = NSLock()
    private var _texts: [String] = []
    private var _failure: RelayFailure?
    private var _isDone = false

    var texts: [String] { lock.withLock { _texts } }
    var failure: RelayFailure? { lock.withLock { _failure } }
    var isDone: Bool { lock.withLock { _isDone } }

    init(_ updates: RelayClient.Updates) {
        Task {
            do {
                for try await update in updates {
                    let text = switch update {
                    case .snapshot(let body, _): "[\(String(decoding: body, as: UTF8.self))]"
                    case .event(_, let body): String(decoding: body, as: UTF8.self)
                    }
                    lock.withLock { _texts.append(text) }
                }
            } catch {
                lock.withLock { _failure = error as? RelayFailure }
            }
            lock.withLock { _isDone = true }
        }
    }
}
