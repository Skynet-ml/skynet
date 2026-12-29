import Foundation
import Testing

@testable import SkynetCore

struct RelayClientTests {
    let relay = FakeRelay()
    let clock = RelayManualClock()

    private func makeClient() -> RelayClient {
        RelayClient(route: relay, clock: clock, random: { 0 }, makeSession: { [relay] in relay.makeSession() })
    }

    private func follow(_ client: RelayClient) async -> Follower {
        Follower(await client.follow("chats") { try RemoteCommand(.chatsFollowList, body: ["after": $0 ?? ""]) })
    }

    private func stopCommand() throws -> RemoteCommand {
        try RemoteCommand(.chatsStop, chatID: "c", turnID: "t")
    }

    private func connect(_ client: RelayClient) async {
        await client.start()
        await reaches(.connected, client)
    }

    private func reaches(_ state: RelayState, _ client: RelayClient) async {
        await eventually("state \(state)") { await client.states().first { _ in true } == state }
    }

    /// Ends the wait before the next try.
    private func retry(_ client: RelayClient) async {
        await client.start()
    }

    // MARK: Events

    @Test func followStartsWithASnapshot() async {
        relay.write("a")
        let client = makeClient()
        let follower = await follow(client)
        await connect(client)
        await eventually("snapshot") { follower.texts == ["[a]"] }
        relay.write("b")
        await eventually("event") { follower.texts == ["[a]", "b"] }
    }

    @Test func aReconnectAtEachEventLosesAndRepeatsNothing() async {
        let client = makeClient()
        let follower = await follow(client)
        await connect(client)
        await eventually("snapshot") { follower.texts == ["[]"] }
        for number in 0..<8 {
            relay.write("before \(number)")
            relay.dropStream()
            relay.write("during \(number)")
            await reaches(.waiting(.unreachable), client)
            await retry(client)
            await reaches(.connected, client)
        }
        let expected = ["[]"] + (0..<8).flatMap { ["before \($0)", "during \($0)"] }
        await eventually("all events") { follower.texts.count >= expected.count }
        #expect(follower.texts == expected)
        #expect(relay.sessionCount == 1)
    }

    @Test func expiredFramesContinueFromTheLastEventOfTheTopic() async {
        let client = makeClient()
        let follower = await follow(client)
        await connect(client)
        relay.write("a")
        await eventually("event") { follower.texts.last == "a" || follower.texts == ["[a]"] }
        relay.dropStream()
        relay.write("b")
        relay.expireFrames()
        await reaches(.waiting(.unreachable), client)
        await retry(client)
        await eventually("expired") { relay.openedAfter.count == 2 && clock.delays.contains { $0 < .seconds(15) } }
        await retry(client)
        await reaches(.connected, client)
        relay.write("c")
        await eventually("no gap") { follower.texts.suffix(2) == ["b", "c"] }
        #expect(relay.sessionCount == 2)
        #expect(relay.openedAfter.last == .some(nil))
        #expect(follower.texts.filter { $0 == "b" }.count == 1)
    }

    @Test func anExpiredEventIDGivesANewSnapshot() async {
        let client = makeClient()
        let follower = await follow(client)
        await connect(client)
        await eventually("snapshot") { follower.texts == ["[]"] }
        relay.write("a")
        await eventually("event") { follower.texts == ["[]", "a"] }
        relay.restartComputer(losingLogAfter: "b")
        await eventually("new snapshot") { follower.texts == ["[]", "a", "[a,b]"] }
    }

    @Test func aBadEventIsAnErrorAndANewSessionFillsTheGap() async {
        relay.write("0")
        let client = makeClient()
        let follower = await follow(client)
        await connect(client)
        await eventually("snapshot") { follower.texts == ["[0]"] }
        relay.writeBadFrame()
        await reaches(.waiting(.badEvent), client)
        relay.write("a")
        await retry(client)
        await eventually("event") { follower.texts == ["[0]", "a"] }
        #expect(relay.sessionCount == 2)
    }

    @Test func aSecondFollowerReplacesTheFirst() async {
        relay.write("a")
        let client = makeClient()
        let first = await follow(client)
        await connect(client)
        await eventually("first") { first.texts == ["[a]"] }
        let second = await follow(client)
        await eventually("second") { second.texts == ["[a]"] }
        await eventually("first ended") { first.isDone }
        relay.write("b")
        await eventually("event") { second.texts == ["[a]", "b"] }
    }

    @Test func aRefusedTopicEndsWithItsError() async {
        relay.refuse = { $0.type == .chatsFollowList ? .refused(code: "not_allowed") : nil }
        let client = makeClient()
        let follower = await follow(client)
        await connect(client)
        await eventually("ended") { follower.failure == .refused(code: "not_allowed") }
    }

    // MARK: Session

    @Test func aSessionIsRenewedAfterItsLifetime() async throws {
        relay.write("0")
        let client = makeClient()
        let follower = await follow(client)
        await connect(client)
        await eventually("snapshot") { follower.texts == ["[0]"] }
        await eventually("never more than 24 hours") { clock.delays.last == .seconds(24 * 60 * 60) }
        clock.advance(by: .seconds(24 * 60 * 60))
        await eventually("keys deleted") { relay.endedSessions == [1] }
        relay.write("a")
        await eventually("delay") { !clock.delays.isEmpty }
        await retry(client)
        await eventually("event") { follower.texts == ["[0]", "a"] }
        #expect(relay.sessionCount == 2)
        #expect(try await client.send(try stopCommand()) == Data("done chats.stop".utf8))
    }

    @Test func aRestartedComputerGetsANewSession() async {
        relay.write("0")
        let client = makeClient()
        let follower = await follow(client)
        await connect(client)
        await eventually("snapshot") { follower.texts == ["[0]"] }
        relay.restartComputer()
        relay.write("a")
        await eventually("event") { follower.texts == ["[0]", "a"] }
        // The stream stays open, so nothing waits for a new try.
        #expect(relay.openedAfter.count == 1)
    }

    @Test func aComputerThatDoesNotAnswerIsOffline() async {
        relay.isSilent = true
        let client = makeClient()
        await client.start()
        await eventually("timer") { clock.delays == [.seconds(15)] }
        clock.advance(by: .seconds(15))
        await reaches(.waiting(.offline), client)
    }

    @Test func stopDeletesTheKeysAndEndsTheFollowers() async {
        let client = makeClient()
        let follower = await follow(client)
        await connect(client)
        await client.stop()
        await eventually("ended") { follower.isDone }
        #expect(relay.endedSessions == [1])
    }

    // MARK: Delays

    @Test func delaysGrowToALimit() async {
        relay.openErrors = Array(repeating: URLError(.notConnectedToInternet), count: 12)
        let client = makeClient()
        await client.start()
        var delays: [Duration] = []
        for number in 1...12 {
            await eventually("delay \(number)") { relay.openedAfter.count == number && !clock.delays.isEmpty }
            delays += clock.delays
            clock.advance(by: clock.delays.first ?? .zero)
        }
        #expect(delays == [1, 2, 4, 8, 16, 32, 64, 128, 150, 150, 150, 150].map { .seconds($0) })
        await reaches(.connected, client)
    }

    @Test func theRandomPartStaysInTheLimits() {
        var backoff = RelayBackoff(random: { 0.999 })
        #expect(backoff.next() < .seconds(2))
        for _ in 0..<70 { #expect(backoff.next() <= .seconds(300)) }
    }

    @Test func badEventsDoNotMakeAFastLoop() async {
        let client = makeClient()
        await connect(client)
        for seconds in [1, 2, 4] {
            relay.writeBadFrame()
            await eventually("delay \(seconds)") { clock.delays.first == .seconds(seconds) }
            clock.advance(by: .seconds(seconds))
            await reaches(.connected, client)
        }
    }

    @Test func aLongGoodConnectionForgetsTheOldFailures() async {
        relay.openErrors = Array(repeating: RelayFailure.limit, count: 4)
        let client = makeClient()
        await client.start()
        for seconds in [1, 2, 4, 8] {
            await eventually("delay \(seconds)") { clock.delays.first == .seconds(seconds) }
            clock.advance(by: .seconds(seconds))
        }
        await reaches(.connected, client)
        await eventually("timers") { clock.delays.contains { $0 > .seconds(60 * 60) } }
        for _ in 0..<50 { await Task.yield() }
        clock.advance(by: .seconds(60 * 60))
        for _ in 0..<50 { await Task.yield() }
        relay.dropStream()
        await reaches(.waiting(.unreachable), client)
        await eventually("short again") { clock.delays.first == .seconds(1) }
    }

    @Test func aShortGoodConnectionKeepsTheDelay() async {
        relay.openErrors = [RelayFailure.limit, RelayFailure.limit]
        let client = makeClient()
        await client.start()
        for seconds in [1, 2] {
            await eventually("delay \(seconds)") { clock.delays.first == .seconds(seconds) }
            clock.advance(by: .seconds(seconds))
        }
        await reaches(.connected, client)
        clock.advance(by: .seconds(59))
        relay.dropStream(RelayFailure.limit)
        await eventually("longer") { clock.delays.first == .seconds(4) }
    }

    // MARK: Late answers

    @Test func aFailedPostOfAnOldSessionDoesNotTouchTheNewSession() async throws {
        let client = makeClient()
        await connect(client)
        let gate = AsyncStream<Void>.makeStream()
        relay.hold = { for await _ in gate.stream { return } }
        let command = try stopCommand()
        let first = Task { try await client.send(command) }
        await eventually("held") { relay.held == 1 }
        relay.hold = {}
        relay.restartComputer()
        await #expect(throws: RelayFailure.answerLost) { try await first.value }
        await reaches(.connected, client)

        // The repeat waits for its answer when the old post fails.
        relay.losesAnswers = true
        let second = Task { try await client.send(command) }
        await eventually("repeat is not blocked") { relay.runs == [command.id] }
        relay.check = { _ in .offline }
        gate.continuation.finish()
        for _ in 0..<50 { await Task.yield() }
        await reaches(.connected, client)
        relay.answer(command)
        #expect(try await second.value == Data("done chats.stop".utf8))
    }

    @Test func aCommandThatEndedDuringTheQuestionIsNotSent() async throws {
        let client = makeClient()
        await connect(client)
        let (answers, answer) = AsyncStream.makeStream(of: Void.self)
        let late = try stopCommand()
        let asked = AsyncStream.makeStream(of: Void.self)
        relay.question = { command in
            guard command.id == late.id else { return }
            asked.continuation.yield()
            for await _ in answers { return }
        }
        let first = Task { try await client.send(late, timeout: .seconds(5)) }
        for await _ in asked.stream { break }
        await eventually("The time limit runs") { clock.delays.contains(.seconds(5)) }
        clock.advance(by: .seconds(5))
        await #expect(throws: RelayFailure.unreachable) { try await first.value }

        // The person tries the same command again while the old question is open.
        relay.question = nil
        let second = Task { try await client.send(late, timeout: .seconds(61)) }
        await eventually("The second try waits") { clock.delays.contains(.seconds(61)) }
        let next = try stopCommand()
        let third = Task { try await client.send(next) }
        answer.yield()
        _ = try await second.value
        _ = try await third.value
        #expect(relay.commands.map(\.id).filter { $0 == late.id }.count == 1)
    }

    @Test func aCommandThatEndedWhileTheNextOneAskedIsNotSent() async throws {
        let client = makeClient()
        await connect(client)
        let (answers, answer) = AsyncStream.makeStream(of: Void.self)
        let first = try stopCommand()
        let second = try stopCommand()
        let asked = AsyncStream.makeStream(of: Void.self)
        let begin = AsyncStream.makeStream(of: Void.self)
        relay.question = { command in
            if command.id == first.id { for await _ in begin.stream { return } }
            guard command.id == second.id else { return }
            asked.continuation.yield()
            for await _ in answers { return }
        }
        let short = Task { try await client.send(first, timeout: .seconds(5)) }
        await eventually("The first command waits") { clock.delays.contains(.seconds(5)) }
        let long = Task { try await client.send(second, timeout: .seconds(61)) }
        await eventually("The second command waits") { clock.delays.contains(.seconds(61)) }
        begin.continuation.yield()
        for await _ in asked.stream { break }
        clock.advance(by: .seconds(5))
        await #expect(throws: RelayFailure.unreachable) { try await short.value }
        answer.yield()
        _ = try await long.value
        #expect(relay.commands.map(\.id) == [second.id])
    }

    @Test func aNewFollowerGetsNoEventBeforeItsSnapshot() async {
        relay.write("a")
        let client = makeClient()
        let first = await follow(client)
        await connect(client)
        await eventually("first") { first.texts == ["[a]"] }
        let gate = AsyncStream<Void>.makeStream()
        relay.hold = { for await _ in gate.stream { return } }
        let second = await follow(client)
        await eventually("held") { relay.held == 1 }
        relay.write("b")
        for _ in 0..<50 { await Task.yield() }
        gate.continuation.finish()
        await eventually("snapshot") { !second.texts.isEmpty }
        relay.write("c")
        await eventually("event") { second.texts.last == "c" }
        #expect(second.texts == ["[a,b]", "c"])
    }

    // MARK: Commands

    @Test func aRepeatWithTheSameIDRunsOneTime() async throws {
        let client = makeClient()
        await connect(client)
        let command = try stopCommand()
        relay.postErrors = [URLError(.timedOut)]
        relay.losesAnswers = true
        await #expect(throws: RelayFailure.answerLost) { try await client.send(command) }
        relay.losesAnswers = false
        #expect(try await client.send(command) == Data("done chats.stop".utf8))
        #expect(relay.commands.map(\.id) == [command.id, command.id])
        #expect(relay.runs == [command.id])
    }

    @Test func aRepeatInANewSessionRunsOneTime() async throws {
        let client = makeClient()
        await connect(client)
        relay.losesAnswers = true
        let command = try stopCommand()
        let first = Task { try await client.send(command) }
        await eventually("run") { relay.runs == [command.id] }
        relay.restartComputer()
        await #expect(throws: RelayFailure.answerLost) { try await first.value }
        relay.losesAnswers = false
        await reaches(.connected, client)
        #expect(try await client.send(command) == Data("done chats.stop".utf8))
        #expect(relay.runs == [command.id])
    }

    @Test func theClientNeverRepeatsACommandByItself() async throws {
        let client = makeClient()
        await connect(client)
        relay.losesAnswers = true
        let command = try RemoteCommand(.chatsSend, chatID: "c")
        let first = Task { try await client.send(command) }
        await eventually("timer") { clock.delays.first == .seconds(60) }
        await eventually("posted") { relay.commands.map(\.id) == [command.id] }
        clock.advance(by: .seconds(60))
        await #expect(throws: RelayFailure.answerLost) { try await first.value }
        relay.dropStream()
        await reaches(.waiting(.unreachable), client)
        await retry(client)
        await reaches(.connected, client)
        #expect(relay.commands.map(\.id) == [command.id])
    }

    @Test func anAnswerArrivesAfterAReconnect() async throws {
        let client = makeClient()
        await connect(client)
        relay.dropStream()
        // The stream is gone, but the client may not know it yet.
        let answer = Task { try await client.send(try stopCommand()) }
        do {
            await reaches(.waiting(.unreachable), client)
            await retry(client)
            #expect(try await answer.value == Data("done chats.stop".utf8))
        } catch {
            #expect(error as? RelayFailure == .unreachable)
            #expect(relay.runs.isEmpty)
        }
    }

    @Test func nothingWaitsForAComputerThatIsOffline() async throws {
        let client = makeClient()
        await connect(client)
        relay.check = { _ in .offline }
        let command = try stopCommand()
        await #expect(throws: RelayFailure.offline) { try await client.send(command) }
        await reaches(.waiting(.offline), client)
        await #expect(throws: RelayFailure.offline) { try await client.send(command) }
        #expect(relay.commands.count == 1)
    }

    @Test func largeCommandsGoInSeveralBatchesInOrder() async throws {
        let client = makeClient()
        await connect(client)
        let commands = try (0..<6).map { _ in try RemoteCommand(.chatsSend, chatID: "c", body: ["text": String(repeating: "a", count: 100 * 1024)]) }
        try await withThrowingTaskGroup(of: Void.self) { group in
            for command in commands { group.addTask { _ = try await client.send(command) } }
            try await group.waitForAll()
        }
        #expect(Set(relay.runs) == Set(commands.map(\.id)))
        #expect(relay.posts.allSatisfy { $0.count == 1 })
    }

    @Test func noConsentFailsOnlyTheCommandThatNeedsIt() async throws {
        let client = makeClient()
        await connect(client)
        relay.check = { $0.contains { $0.type == .chatsSend } ? .noConsent : nil }
        let gate = AsyncStream<Void>.makeStream()
        relay.hold = { for await _ in gate.stream { return } }
        let send = { (command: RemoteCommand) in Task { try await client.send(command) } }
        // The next two commands wait for this one, so they go in one batch.
        let first = send(try RemoteCommand(.chatsDeny, chatID: "c", turnID: "t", callID: "a"))
        await eventually("held") { relay.held == 1 }
        let stop = send(try stopCommand())
        let text = send(try RemoteCommand(.chatsSend, chatID: "c"))
        await eventually("waiting") { clock.delays.prefix(3) == [.seconds(60), .seconds(60), .seconds(60)] }
        gate.continuation.finish()
        #expect(try await first.value == Data("done chats.deny".utf8))
        #expect(try await stop.value == Data("done chats.stop".utf8))
        await #expect(throws: RelayFailure.noConsent) { try await text.value }
        #expect(relay.posts.map(\.count) == [1, 2, 1, 1])
        await reaches(.connected, client)
    }

    @Test func aLimitFailsTheCommandAndKeepsTheConnection() async {
        let client = makeClient()
        await connect(client)
        relay.check = { _ in .limit }
        await #expect(throws: RelayFailure.limit) {
            try await client.send(try stopCommand())
        }
        await reaches(.connected, client)
    }

    // MARK: The computer goes and comes

    @Test func aComputerThatComesBackContinuesOnTheSameStream() async {
        relay.write("0")
        let client = makeClient()
        let follower = await follow(client)
        await connect(client)
        await eventually("snapshot") { follower.texts == ["[0]"] }
        relay.setOnline(false)
        await reaches(.waiting(.offline), client)
        relay.setOnline(true)
        await reaches(.connected, client)
        relay.write("a")
        await eventually("event") { follower.texts == ["[0]", "a"] }
        #expect(relay.openedAfter.count == 1)
    }

    /// The server can also refuse the post, because the computer is offline.
    @Test(arguments: [true, false], [nil, RelayFailure.offline])
    func aFollowThatWaitsForAnOfflineComputerRunsAgain(_ comesBackAtOnce: Bool, _ error: RelayFailure?) async {
        let client = makeClient()
        await connect(client)
        let states = StateLog(await client.states())
        await eventually("first state") { states.items == [.connected] }
        let gate = AsyncStream<Void>.makeStream()
        relay.hold = { for await _ in gate.stream { return } }
        let follower = await follow(client)
        await eventually("held") { relay.held == 1 }
        relay.setOnline(false)
        if !comesBackAtOnce { await reaches(.waiting(.offline), client) }
        relay.postErrors = error.map { [$0] } ?? []
        if comesBackAtOnce { relay.setOnline(true) }
        await eventually("offline") { states.items.contains(.waiting(.offline)) }
        gate.continuation.finish()
        await eventually("the first follow arrives") { relay.commands.count >= 1 }
        if !comesBackAtOnce {
            // A wrong end of the stream needs a moment to show.
            try? await Task.sleep(for: .milliseconds(50))
            relay.setOnline(true)
        }
        await eventually("followed again") { relay.commands.count == 2 }
        relay.write("a")
        await eventually("event") { follower.texts.last == "a" }
        #expect(states.items == [.connected, .waiting(.offline), .connected])
        #expect(relay.openedAfter.count == 1)
        #expect(relay.endedSessions.isEmpty)
    }

    @Test func aCompleteStateCanComeAgain() async {
        let client = makeClient()
        let follower = await follow(client)
        await connect(client)
        await eventually("snapshot") { follower.texts == ["[]"] }
        relay.writeState("same")
        relay.writeState("same")
        await eventually("both") { follower.texts == ["[]", "same", "same"] }
    }

    @Test func aNewNetworkOpensANewStreamFromTheLastFrame() async {
        let client = makeClient()
        let follower = await follow(client)
        await connect(client)
        await eventually("snapshot") { follower.texts == ["[]"] }
        await client.start(isNewNetwork: true)
        await eventually("new stream") { relay.openedAfter.count == 2 }
        await reaches(.connected, client)
        #expect(relay.openedAfter.last != .some(nil))
        #expect(relay.sessionCount == 1)
        relay.write("a")
        await eventually("event") { follower.texts == ["[]", "a"] }
    }

    @Test func noConsentAtTheStreamStopsTheTries() async {
        relay.openErrors = [RelayFailure.noConsent]
        let client = makeClient()
        await client.start()
        await reaches(.stopped(.noConsent), client)
        #expect(clock.delays.isEmpty)
        await client.start()
        await reaches(.connected, client)
    }

    // MARK: Final errors

    @Test func aRemovedPhoneStops() async {
        let client = makeClient()
        let follower = await follow(client)
        await connect(client)
        relay.dropStream(RelayFailure.removed)
        await reaches(.stopped(.removed), client)
        await eventually("follower ended") { follower.failure == .removed }
        #expect(relay.endedSessions == [1])
        #expect(clock.delays.isEmpty)
        await #expect(throws: RelayFailure.removed) {
            try await client.send(try stopCommand())
        }
    }

    @Test(arguments: [RelayFailure.keyChanged, .updateNeeded(.phone), .updateNeeded(.computer)])
    func aWrongKeyOrVersionSendsNothing(_ failure: RelayFailure) async {
        relay.startError = failure
        let client = makeClient()
        await client.start()
        await reaches(.stopped(failure), client)
        #expect(relay.posts.isEmpty)
        #expect(relay.openedAfter.count == 1)
    }
}

/// Collects what a follower gets. A snapshot has brackets.
private final class Follower: @unchecked Sendable {
    private let lock = NSLock()
    private var _texts: [String] = []
    private var _isDone = false
    private var _failure: RelayFailure?

    var texts: [String] { lock.withLock { _texts } }
    var isDone: Bool { lock.withLock { _isDone } }
    var failure: RelayFailure? { lock.withLock { _failure } }

    init(_ updates: RelayClient.Updates) {
        Task {
            do {
                for try await update in updates {
                    lock.withLock {
                        switch update {
                        case .snapshot(let body, _): _texts.append("[\(String(decoding: body, as: UTF8.self))]")
                        case .event(_, let body): _texts.append(String(decoding: body, as: UTF8.self))
                        }
                    }
                }
            } catch {
                lock.withLock { _failure = error as? RelayFailure }
            }
            lock.withLock { _isDone = true }
        }
    }
}

private final class StateLog: @unchecked Sendable {
    private let lock = NSLock()
    private var _items: [RelayState] = []

    var items: [RelayState] { lock.withLock { _items } }

    init(_ states: AsyncStream<RelayState>) {
        Task {
            for await state in states { lock.withLock { _items.append(state) } }
        }
    }
}
