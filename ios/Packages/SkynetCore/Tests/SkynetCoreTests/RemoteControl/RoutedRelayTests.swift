import Foundation
import Synchronization
import Testing

@testable import SkynetCore

/// One computer with a server route and two direct addresses.
struct RoutedRelayTests {
    static let wifi = RouteChooserTests.home
    static let tailscale = RouteChooserTests.tailscale

    let home = FakeHome()
    let clock = RelayManualClock()
    let saved = SavedRoutes()

    private func makeRelay(
        _ addresses: [ComputerAddress] = [wifi], isDirectOn: Bool = true, mayUseLocalNetwork: Bool = true
    ) -> RoutedRelay {
        let access = DirectAccess(addresses: addresses, keyHash: FakeHome.keyHash)
        home.access = .success(access)
        var record = RouteRecord()
        record.access = access
        return makeRelay(record, isDirectOn: isDirectOn, mayUseLocalNetwork: mayUseLocalNetwork)
    }

    private func makeRelay(
        _ record: RouteRecord, isDirectOn: Bool = true, mayUseLocalNetwork: Bool = true
    ) -> RoutedRelay {
        let setup = RouteSetup(
            server: FakeServerRoute(home: home),
            makeDirect: { [home, clock] address, keyHash in
                DirectRoute(
                    socket: FakeSocket(home: home, address: address), keyHash: keyHash,
                    identity: DirectIdentity(
                        computerID: "c1", phoneID: "p1", deviceKey: try! RemoteVectors.shared.signer("device")),
                    clock: clock)
            },
            makeSession: { [home] in home.makeSession() },
            save: { [saved] in saved.add($0) })
        return RoutedRelay(
            setup: setup, record: record, isDirectOn: isDirectOn, mayUseLocalNetwork: mayUseLocalNetwork,
            clock: clock, random: { 0 })
    }

    private func follow(_ relay: RoutedRelay, _ topic: String = "chat") async -> TopicReader {
        TopicReader(await relay.follow(topic) { last in
            var body = ["topic": topic]
            body["after"] = last
            return try RemoteCommand(.chatsFollowList, body: body)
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
        // The server client has its own wait of 60 seconds. It must not look like the next test.
        await eventually("server timer") { clock.delays.contains(.seconds(60)) }
        await pass(.seconds(2))
        await eventually("next test") { clock.delays.contains(.seconds(60)) }
    }

    private func command(_ name: String, _ type: RemoteCommandType = .gitStatus) -> RemoteCommand {
        FakeHome.command(name, type)
    }

    /// Opens the direct route and waits until the server route is closed.
    private func startOnDirect(_ relay: RoutedRelay) async {
        await relay.start()
        await reaches(.direct, relay)
        await eventually("one route") { home.openRoutes == [Self.wifi.host] }
    }

    private static let stale = RelayFailure.refused(code: RoutedRelay.serverNeededCode)
    private static let consent = RelayFailure.refused(
        code: RoutedRelay.serverNeededCode, reason: RoutedRelay.consentReason)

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
    private func startWithoutAccess(_ relay: RoutedRelay, last: ComputerAddress = wifi) async {
        home.set(Self.wifi.host, .accessRefused)
        await relay.start()
        await reaches(.server, relay)
        // The server client also has a timer of 60 seconds, so one such timer does not prove the end.
        await eventually("tries are over") {
            let delays = clock.delays
            return home.count("try \(last.host)") == 1 && !delays.contains(.seconds(2))
                && delays.count(where: { $0 == .seconds(60) }) == 2
        }
    }

    /// The question stays open during more tries, with the app inactive.
    private func leaveTheQuestionOpen(_ relay: RoutedRelay) async {
        await relay.leaveForeground()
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
        await relay.enterForeground()
        await reaches(.direct, relay)
        #expect(await status(relay).problem == nil)
        await relay.stop()
    }

    @Test func aRefusedQuestionShowsAfterTheAppIsActiveAgain() async {
        let relay = makeRelay()
        await startWithoutAccess(relay)
        await leaveTheQuestionOpen(relay)
        await relay.enterForeground()
        await eventually("refused") { await status(relay).problem == .localAccessRefused }
        // The active app opens the server stream again, so the route can be away for a moment.
        await reaches(.server, relay)
        // The person allows it in Settings and comes back.
        await relay.leaveForeground()
        await relay.enterBackground()
        home.set(Self.wifi.host, .works)
        await relay.enterForeground()
        await reaches(.direct, relay)
        #expect(await status(relay).problem == nil)
        await relay.stop()
    }

    @Test func aSecondStartOrAddressIsNotAnAnswer() async {
        home.set(RouteChooserTests.office.host, .accessRefused)
        let relay = makeRelay([Self.wifi, RouteChooserTests.office])
        await startWithoutAccess(relay, last: RouteChooserTests.office)
        #expect(await status(relay).problem == nil)
        // A screen can call `start` just before the question opens.
        await relay.start()
        await eventually("both again") { home.count("try \(RouteChooserTests.office.host)") == 2 }
        await eventually("tries are over") { clock.delays.contains(.seconds(60)) }
        #expect(await status(relay).problem == nil)
        await relay.stop()
    }

    // MARK: An old try that ends late

    /// What starts a new direct try while an old one runs.
    enum Restart: CaseIterable, Sendable { case start, twoStarts, front, background, stop, network, options }

    private func restart(_ relay: RoutedRelay, _ restart: Restart) async {
        switch restart {
        case .start: await relay.start()
        case .twoStarts:
            await relay.start()
            await relay.start()
        case .front:
            await relay.leaveForeground()
            await relay.enterForeground()
        case .background:
            await relay.enterBackground()
            await relay.enterForeground()
        case .stop:
            Task { await relay.stop() }
            await eventually("server closed") { !home.openRoutes.contains("server") }
            await relay.start()
        case .network: await relay.networkChanged(to: "office")
        case .options:
            await relay.setOptions(isDirectOn: false, mayUseLocalNetwork: true)
            await relay.setOptions(isDirectOn: true, mayUseLocalNetwork: true)
        }
    }

    /// The server route works, and the proof of the first direct try is on its way.
    private func startWithALateProof(_ relay: RoutedRelay) async {
        home.holdNextProof()
        await relay.start()
        await eventually("late proof") { home.isHoldingProof }
        await reaches(.server, relay)
    }

    /// The computer keeps only the connection that proves its phone last.
    @Test(arguments: Restart.allCases) func aLateOldTryReplacesNoNewConnection(_ change: Restart) async {
        let relay = makeRelay()
        await startWithALateProof(relay)
        await restart(relay, change)
        // Time for a new try that does not wait. It would reach the computer before the old one.
        for _ in 0..<200 where home.count("open \(Self.wifi.host)") == 0 {
            try? await Task.sleep(for: .milliseconds(1))
        }
        #expect(home.count("try \(Self.wifi.host)") == 1)
        home.releaseProof()
        await eventually("one route") {
            let kind = await status(relay).kind
            return kind == .direct && home.openRoutes == [Self.wifi.host]
        }
        #expect(home.count("try \(Self.wifi.host)") == 2)
        #expect(home.notes.last { $0.hasSuffix(" \(Self.wifi.host)") } == "open \(Self.wifi.host)")
        await relay.stop()
    }

    @Test func anOldTryThatNeverEndsHoldsTheNextOneForAShortTime() async {
        let relay = makeRelay()
        await startWithALateProof(relay)
        await relay.start()
        await pass(RoutedRelay.closeTime)
        await reaches(.direct, relay)
        await eventually("one route") { home.openRoutes == [Self.wifi.host] }
        await relay.stop()
        home.releaseProof()
    }

    /// `stop` also comes with a sign-out and with the choice of another computer.
    @Test(arguments: [true, false]) func aCloseDuringTheWaitOpensNothing(_ isStop: Bool) async {
        let relay = makeRelay()
        await startWithALateProof(relay)
        await relay.start()
        await eventually("wait") { clock.delays.contains(RoutedRelay.closeTime) }
        let close = Task { if isStop { await relay.stop() } else { await relay.enterBackground() } }
        await eventually("try closed") { !clock.delays.contains(.seconds(2)) }
        home.releaseProof()
        await close.value
        await eventually("no wait") { !clock.delays.contains(RoutedRelay.closeTime) }
        #expect(home.count("try \(Self.wifi.host)") == 1)
        if isStop { await eventually("nothing open") { home.openRoutes.isEmpty && clock.delays.isEmpty } }
        await relay.enterForeground()
        await reaches(.direct, relay)
        await relay.stop()
    }

    @Test func aStopEndsAfterItsDirectConnection() async {
        let relay = makeRelay()
        await startWithALateProof(relay)
        let isOver = Mutex(false)
        let stop = Task {
            await relay.stop()
            isOver.withLock { $0 = true }
        }
        await eventually("closing") { clock.delays == [RoutedRelay.closeTime] }
        #expect(!isOver.withLock { $0 })
        home.releaseProof()
        await stop.value
        #expect(clock.delays.isEmpty)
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
        await relay.leaveForeground()
        await relay.enterForeground()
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
        await relay.leaveForeground()
        await pass(.seconds(2))
        await eventually("tries are over") { clock.delays.contains(.seconds(60)) }
        #expect(await status(relay).problem == nil)
        home.set(Self.wifi.host, .works)
        await relay.enterForeground()
        await reaches(.direct, relay)
        await relay.stop()
    }

    @Test func aQuestionOfIOSKeepsTheServerStreamAndTheBackgroundDoesNot() async {
        home.set(Self.wifi.host, .silent)
        let relay = makeRelay()
        await startOnServer(relay)
        let opened = home.count("try server")
        await relay.leaveForeground()
        await relay.enterForeground()
        try? await Task.sleep(for: .milliseconds(100))
        #expect(home.count("try server") == opened)
        await relay.leaveForeground()
        await relay.enterBackground()
        await relay.enterForeground()
        await eventually("new stream") { home.count("try server") == opened + 1 }
        await relay.stop()
    }

    @Test func anAppThatIsActiveAgainConnectsAStoppedRelay() async {
        let relay = makeRelay()
        await relay.leaveForeground()
        await relay.enterForeground()
        await reaches(.direct, relay)
        await relay.stop()
    }

    @Test func aLateListOfAnOldRouteIsNotKept() async {
        let relay = makeRelay()
        home.holdsAccess = true
        home.access = .success(DirectAccess(addresses: [Self.tailscale], keyHash: Data(count: 32)))
        await startOnServer(relay)
        await eventually("asked") { home.heldAccessCount == 1 }
        home.holdsAccess = false
        home.access = .success(DirectAccess(addresses: [Self.wifi], keyHash: FakeHome.keyHash))
        // A command without an answer keeps the old route open for some time.
        home.losesAnswers = ["server"]
        let answer = Task { try await relay.send(command("a")) }
        await eventually("on the way") { home.runs == ["a"] }
        home.set(Self.wifi.host, .works)
        await relay.start()
        await reaches(.direct, relay)
        home.releaseAccess()
        await pass(.seconds(5))
        await #expect(throws: RelayFailure.answerLost) { try await answer.value }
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
            await pass(.seconds(30))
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
        // The old route never answers. The command can have run, so it does not go out again.
        await pass(.seconds(5))
        await #expect(throws: RelayFailure.answerLost) { try await answer.value }
        #expect(home.arrivals == ["server a"])
        #expect(home.runs == ["a"])
        await eventually("one route") { home.openRoutes == [Self.wifi.host] }
        await relay.stop()
    }

    @Test func aCommandDuringALossRunsOneTime() async throws {
        let relay = makeRelay()
        await startOnDirect(relay)
        home.losesAnswers = [Self.wifi.host]
        let answer = Task { try await relay.send(command("a")) }
        await eventually("on the way") { home.runs == ["a"] }
        home.set(Self.wifi.host, .silent)
        home.drop(Self.wifi.host)
        // Only the caller can decide, after it asked the computer.
        await #expect(throws: RelayFailure.answerLost) { try await answer.value }
        await reaches(.server, relay)
        #expect(home.arrivals == ["\(Self.wifi.host) a"])
        #expect(home.faults.isEmpty)
        await relay.stop()
    }

    @Test func aRouteThatComesAndGoesIsLeftAloneForFiveMinutes() async {
        let relay = makeRelay()
        await startOnDirect(relay)
        home.drop(Self.wifi.host)
        await reaches(.server, relay)
        await relay.start()
        await eventually("wait") { clock.delays.contains(.seconds(300)) }
        #expect(home.count("try \(Self.wifi.host)") == 1)
        // A change of the network ends the wait.
        await relay.networkChanged(to: "other")
        await reaches(.direct, relay)
        #expect(home.count("try \(Self.wifi.host)") == 2)
        await relay.stop()
    }

    @Test func aDirectRouteThatDropsWithNoServerComesBackAtOnce() async {
        let relay = makeRelay()
        await startOnDirect(relay)
        home.set("server", .silent)
        home.drop(Self.wifi.host)
        await reaches(nil, relay)
        await relay.start()
        await reaches(.direct, relay)
        #expect(home.count("try \(Self.wifi.host)") == 2)
        await relay.stop()
    }

    // MARK: Commands that need the server

    @Test func aCommandWithTextUsesTheServerFromTheStart() async throws {
        let relay = makeRelay()
        await startOnDirect(relay)
        #expect(try await relay.send(command("text", .newChatStart)) == Data("result 1".utf8))
        #expect(try await relay.send(command("other")) == Data("result 2".utf8))
        #expect(home.arrivals == ["server text", "\(Self.wifi.host) other"])
        #expect(await status(relay).kind == .direct)
        #expect(home.openRoutes.contains(Self.wifi.host))
        await relay.stop()
    }

    @Test func aConsentRefusalSendsOnlyThisCommandOverTheServer() async throws {
        // The phone does not know that this type needs the consent.
        home.refusal = { route, command in
            route != "server" && command.idBytes == Data("new".utf8) ? Self.consent : nil
        }
        let relay = makeRelay()
        await startOnDirect(relay)
        #expect(try await relay.send(command("new")) == Data("result 1".utf8))
        #expect(try await relay.send(command("other")) == Data("result 2".utf8))
        // The same id arrived over the server, and the direct connection stays.
        #expect(home.arrivals == ["server new", "\(Self.wifi.host) other"])
        #expect(await status(relay).kind == .direct)
        #expect(await status(relay).problem == nil)
        #expect(home.count("close \(Self.wifi.host)") == 0)
        await relay.stop()
    }

    @Test func aStaleListMovesEachCommandToTheServer() async throws {
        let relay = makeRelay()
        await startOnDirect(relay)
        // The question for the addresses can still be on the way. Its refusal would end "a" too.
        home.refusal = { route, command in
            route == "server" || command.type == .routeAddresses ? nil : Self.stale
        }
        #expect(try await relay.send(command("a")) == Data("result 1".utf8))
        await reaches(.server, relay)
        #expect(await status(relay).problem == .serverNeeded)
        #expect(try await relay.send(command("b")) == Data("result 2".utf8))
        #expect(home.arrivals == ["server a", "server b"])
        await eventually("closed") { home.openRoutes == ["server"] }
        await relay.stop()
    }

    @Test func aStaleListWinsOverAConsentRefusal() async throws {
        let relay = makeRelay()
        await startOnDirect(relay)
        // The question for the addresses can still be on the way, so it gets no refusal.
        home.refusal = { route, command in
            if route == "server" || command.type == .routeAddresses { return nil }
            return command.idBytes == Data("new".utf8) ? Self.consent : Self.stale
        }
        #expect(try await relay.send(command("new")) == Data("result 1".utf8))
        #expect(await status(relay).kind == .direct)
        #expect(try await relay.send(command("a")) == Data("result 2".utf8))
        await reaches(.server, relay)
        #expect(await status(relay).problem == .serverNeeded)
        await relay.stop()
    }

    @Test func withTheServerDownOnlyCommandsWithTextFail() async throws {
        home.serverFailure = .unreachable
        let relay = makeRelay()
        await relay.start()
        await reaches(.direct, relay)
        await #expect(throws: Self.consent) { try await relay.send(command("text", .newChatStart)) }
        #expect(try await relay.send(command("other")) == Data("result 1".utf8))
        #expect(home.arrivals == ["\(Self.wifi.host) other"])
        #expect(await status(relay).kind == .direct)
        await relay.stop()
    }

    @Test func aMissingConsentEndsNoDirectRoute() async throws {
        home.serverFailure = .noConsent
        let relay = makeRelay()
        await relay.start()
        await reaches(.direct, relay)
        await #expect(throws: RelayFailure.noConsent) { try await relay.send(command("text", .newChatStart)) }
        #expect(await status(relay).kind == .direct)
        #expect(try await relay.send(command("other")) == Data("result 1".utf8))
        await relay.stop()
    }

    @Test func theLimitsFollowThePresentRoute() async throws {
        let relay = makeRelay()
        await startOnDirect(relay)
        let reader = Task { () -> RemoteLimits? in
            for await limits in await relay.limitUpdates() { return limits }
            return nil
        }
        let limits = RemoteLimits(
            allChats: true, folders: [], highestMode: "ask", groups: [], sessionApproval: false)
        home.send(limits, over: Self.wifi.host)
        #expect(await reader.value == limits)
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
        home.computerGoesOffline()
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
        home.refusal = { _, command in command.type == .gitStatus ? .refused(code: "not_allowed") : nil }
        let relay = makeRelay()
        await relay.start()
        await reaches(.direct, relay)
        await #expect(throws: RelayFailure.refused(code: "not_allowed")) { try await relay.send(command("a")) }
        #expect(await status(relay).kind == .direct)
        await relay.stop()
    }

    @Test func aComputerWithNoListMovesToTheServer() async {
        home.refusal = { route, _ in route == "server" ? nil : Self.stale }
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

    @Test func aNetworkThatComesAndGoesLosesNothing() async {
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
        await eventually("end") { reader.texts.last?.contains("end") == true }
        let numbers = reader.texts.joined(separator: ",")
            .filter { !"[]".contains($0) }.split(separator: ",").map(String.init)
        // A snapshot can replace the start, but nothing is missing and nothing comes two times.
        #expect(numbers == (0..<60).map(String.init) + ["end"])
        #expect(home.faults.isEmpty)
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
        let relay = makeRelay(RouteRecord())
        home.access = .success(DirectAccess(addresses: [Self.wifi], keyHash: FakeHome.keyHash))
        await relay.networkChanged(to: "wifi")
        await relay.start()
        await reaches(.direct, relay)
        #expect(saved.last?.access?.addresses == [Self.wifi])
        #expect(saved.last?.lastGood == ["wifi": Self.wifi])
        await relay.stop()
    }

    @Test func aComputerThatDoesNotAllowItLosesItsAddresses() async {
        home.set(Self.wifi.host, .silent)
        let relay = makeRelay()
        home.access = .failure(.refused(code: "not_allowed"))
        await relay.start()
        await reaches(.server, relay)
        await eventually("forgotten") { saved.last.map { $0.access == nil } ?? false }
        #expect(await status(relay).hasLocalAddress == false)
        await relay.stop()
    }

    @Test(arguments: [
        ("failed", "no_address"), ("not_allowed", "busy"), ("failed", "error"), ("failed", "cancelled"),
        ("expired", ""),
    ])
    func aRefusalForNowKeepsTheAddresses(code: String, reason: String) async {
        let relay = makeRelay()
        home.access = .failure(.refused(code: code, reason: reason))
        home.holdsAccess = true
        // An open server route would ask its own question.
        home.set("server", .silent)
        await startOnDirect(relay)
        await eventually("question") { home.heldAccessCount == 1 }
        home.releaseAccess()
        // A forgotten address closes the direct route, so this waits longer than that takes.
        try? await Task.sleep(for: .milliseconds(100))
        #expect(await status(relay).kind == .direct)
        #expect(await status(relay).hasLocalAddress)
        #expect(saved.last == nil)
        await relay.stop()
    }

    /// Reaches the server route of a computer whose port is not open, and waits for the first answer.
    private func startWithoutPort() async -> RoutedRelay {
        home.set(Self.wifi.host, .silent)
        let relay = makeRelay()
        home.access = .failure(.refused(code: "failed", reason: "no_address"))
        await relay.start()
        await reaches(.server, relay)
        await waitsForQuestion(RoutedRelay.addressWaits[0])
        #expect(home.accessQuestions == 1)
        return relay
    }

    private func waitsForQuestion(_ wait: Duration, sourceLocation: SourceLocation = #_sourceLocation) async {
        await eventually("wait of \(wait)", sourceLocation: sourceLocation) { clock.delays.contains(wait) }
    }

    @Test func aPortThatOpensLaterIsFound() async {
        let relay = await startWithoutPort()
        #expect(await status(relay).hasLocalAddress)
        #expect(saved.last == nil)
        home.access = .success(DirectAccess(addresses: [Self.tailscale], keyHash: FakeHome.keyHash))
        await pass(RoutedRelay.addressWaits[0])
        await reaches(.privateNetwork, relay)
        #expect(saved.last?.access?.addresses == [Self.tailscale])
        await relay.stop()
    }

    @Test func thePhoneAsksForAClosedPortOnlySomeTimes() async {
        let relay = await startWithoutPort()
        for (index, wait) in RoutedRelay.addressWaits.enumerated() {
            await pass(wait)
            await eventually("question \(index + 2)") { home.accessQuestions == index + 2 }
        }
        let last = home.accessQuestions
        // One more question would need some time to come.
        try? await Task.sleep(for: .milliseconds(100))
        clock.advance(by: .seconds(600))
        try? await Task.sleep(for: .milliseconds(100))
        #expect(home.accessQuestions == last)
        #expect(await status(relay).hasLocalAddress)
        // The person comes back, so the phone asks again.
        await relay.leaveForeground()
        await relay.enterForeground()
        await eventually("new question") { home.accessQuestions == last + 1 }
        await waitsForQuestion(RoutedRelay.addressWaits[0])
        await relay.stop()
    }

    enum End: CaseIterable { case background, pairingRemoved, stop }

    @Test(arguments: End.allCases)
    func noQuestionWaitsAfterTheEnd(_ end: End) async {
        let relay = await startWithoutPort()
        switch end {
        case .background:
            await relay.leaveForeground()
            await relay.enterBackground()
        case .pairingRemoved:
            home.serverFailure = .removed
            // The return of the app connects the server route again at once.
            await relay.enterForeground()
            await eventually("stopped") { await status(relay).state == .stopped(.removed) }
        case .stop:
            await relay.stop()
        }
        await eventually("no wait") { !clock.delays.contains(RoutedRelay.addressWaits[0]) }
        clock.advance(by: RoutedRelay.addressWaits[0])
        #expect(home.accessQuestions == 1)
        await relay.stop()
    }

    private func limits(route: String, terminal: String = "off") -> RemoteLimits {
        RemoteLimits(
            allChats: true, folders: [], highestMode: "ask",
            groups: [.init(group: "route", state: route), .init(group: "terminal", state: terminal)],
            sessionApproval: false)
    }

    /// Sends limits over the server route and waits until the phone has them.
    private func allow(
        _ limits: RemoteLimits, _ relay: RoutedRelay, sourceLocation: SourceLocation = #_sourceLocation
    ) async {
        home.send(limits, over: "server")
        await eventually("limits", sourceLocation: sourceLocation) {
            for await present in await relay.limitUpdates() { return present == limits }
            return false
        }
    }

    /// Reaches the server route of a computer where the person turned the direct route off.
    private func startWithRouteOff() async -> RoutedRelay {
        let relay = makeRelay(RouteRecord())
        home.access = .failure(.refused(code: "not_allowed"))
        await relay.start()
        await reaches(.server, relay)
        await eventually("first question") { home.accessQuestions == 1 }
        await allow(limits(route: "off"), relay)
        return relay
    }

    @Test func aRouteThatThePersonTurnsOnIsFound() async {
        let relay = await startWithRouteOff()
        home.access = .success(DirectAccess(addresses: [Self.wifi], keyHash: FakeHome.keyHash))
        await allow(limits(route: "allowed"), relay)
        await reaches(.direct, relay)
        #expect(saved.last?.access?.addresses == [Self.wifi])
        await relay.stop()
    }

    @Test func aRouteThatThePersonTurnsOnCanOpenItsPortLater() async {
        let relay = await startWithRouteOff()
        home.access = .failure(.refused(code: "failed", reason: "no_address"))
        await allow(limits(route: "allowed"), relay)
        await waitsForQuestion(RoutedRelay.addressWaits[0])
        #expect(home.accessQuestions == 2)
        home.access = .success(DirectAccess(addresses: [Self.wifi], keyHash: FakeHome.keyHash))
        await pass(RoutedRelay.addressWaits[0])
        await reaches(.direct, relay)
        await relay.stop()
    }

    @Test func otherLimitsAskNoQuestion() async {
        let relay = await startWithRouteOff()
        await allow(limits(route: "off", terminal: "allowed"), relay)
        await allow(limits(route: "not_built"), relay)
        // One more question would need some time to come.
        try? await Task.sleep(for: .milliseconds(100))
        #expect(home.accessQuestions == 1)
        await allow(limits(route: "allowed"), relay)
        await eventually("question") { home.accessQuestions == 2 }
        await allow(limits(route: "allowed", terminal: "allowed"), relay)
        await allow(limits(route: "off"), relay)
        try? await Task.sleep(for: .milliseconds(100))
        #expect(home.accessQuestions == 2)
        await relay.stop()
    }

    @Test func theFirstLimitsAskNoSecondQuestion() async {
        let relay = makeRelay(RouteRecord())
        home.access = .failure(.refused(code: "busy"))
        await relay.start()
        await reaches(.server, relay)
        await eventually("first question") { home.accessQuestions == 1 }
        await allow(limits(route: "allowed"), relay)
        try? await Task.sleep(for: .milliseconds(100))
        #expect(home.accessQuestions == 1)
        await relay.stop()
    }

    @Test func anAnswerWhileTheAppIsAwayStartsNoQuestion() async {
        home.set(Self.wifi.host, .silent)
        let relay = makeRelay()
        home.access = .failure(.refused(code: "failed", reason: "no_address"))
        home.holdsAccess = true
        await relay.start()
        await eventually("question") { home.heldAccessCount == 1 }
        await relay.leaveForeground()
        home.releaseAccess()
        // A wait would need some time to start.
        try? await Task.sleep(for: .milliseconds(100))
        #expect(!clock.delays.contains(RoutedRelay.addressWaits[0]))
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

final class SavedRoutes: @unchecked Sendable {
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
