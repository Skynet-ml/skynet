import Foundation
import Testing

@testable import SkynetCore

/// Joins the texts of the fake relay. An event "gap" does not continue the state.
private struct TextReducer: ComputerChatReducing {
    var transcript: [String] = []
    var status = ComputerChatStatus(mode: .supervised)

    mutating func load(_ snapshot: Data) throws {
        let text = String(decoding: snapshot, as: UTF8.self)
        if text == "unreadable" { throw RelayFailure.badEvent }
        transcript = text.split(separator: ",").map(String.init)
    }

    mutating func apply(id: String?, _ event: Data) throws {
        let text = String(decoding: event, as: UTF8.self)
        if text.hasPrefix("gap") { throw RelayFailure.badEvent }
        transcript.append(text)
    }
}

private struct TextEncoder: ComputerChatEncoding {
    let topic = "chat 1"

    func follow(after lastEventID: String?) throws -> RemoteCommand {
        try RemoteCommand(.chatsFollow, chatID: topic, body: lastEventID.map { ["after": $0] } ?? [:])
    }

    func command(for action: ComputerChatAction) throws -> RemoteCommand {
        if case .takeBack(let messageID) = action {
            return try RemoteCommand(.chatsTakeBack, chatID: topic, body: ["message_id": messageID])
        }
        guard case .send(let text) = action else { return try RemoteCommand(.chatsCompact, chatID: topic) }
        return try RemoteCommand(.chatsSend, chatID: topic, body: ["text": text.text])
    }
}

/// Reads the contents of a chat in the background.
private final class Reader: @unchecked Sendable {
    private let lock = NSLock()
    private var last: ComputerChatContent<[String]>?
    private var end: Result<Void, RelayFailure>?
    private var task: Task<Void, Never>?

    var texts: [String]? { lock.withLock { last?.transcript } }
    var load: Int { lock.withLock { last?.load ?? 0 } }
    var hasEnded: Bool { lock.withLock { end != nil } }
    var failure: RelayFailure? {
        lock.withLock { if case .failure(let failure) = end { failure } else { nil } }
    }

    init(_ contents: ComputerChatSession<TextReducer>.Contents) {
        task = Task { [weak self] in
            do {
                for try await content in contents { self?.set(content) }
                self?.finish(.success(()))
            } catch {
                self?.finish(.failure(RelayFailure(error)))
            }
        }
    }

    func stop() { task?.cancel() }
    private func set(_ content: ComputerChatContent<[String]>) { lock.withLock { last = content } }
    private func finish(_ result: Result<Void, RelayFailure>) { lock.withLock { end = result } }
}

struct ComputerChatSessionTests {
    private let topic = "chat 1"
    private let relay = FakeRelay()
    private let client: RelayClient
    private let session: ComputerChatSession<TextReducer>

    init() {
        client = RelayClient(
            route: relay, clock: RelayManualClock(), random: { 0 },
            makeSession: { [relay] in relay.makeSession() })
        session = ComputerChatSession(relay: client, encoder: TextEncoder(), reducer: TextReducer(),
            statusDelays: [.zero, .milliseconds(200), .milliseconds(200)])
    }

    private var follows: [String] {
        relay.commands.filter { $0.type == .chatsFollow }.map { String(decoding: $0.body, as: UTF8.self) }
    }

    private func reaches(_ state: RelayState) async {
        await eventually("state \(state)") { await client.states().first { _ in true } == state }
    }

    private func open() async -> Reader {
        let reader = Reader(await session.contents())
        await client.start()
        await reaches(.connected)
        return reader
    }

    private func reconnect() async {
        await reaches(.waiting(.unreachable))
        await client.start()
        await reaches(.connected)
    }

    @Test func aRejoinAtEachEventHasNoGap() async {
        relay.write("a", topic: topic)
        let reader = await open()
        await eventually("snapshot") { reader.texts == ["a"] }
        var expected = ["a"]
        for number in 0..<5 {
            relay.write("before \(number)", topic: topic)
            relay.dropStream()
            relay.write("during \(number)", topic: topic)
            await reconnect()
            expected += ["before \(number)", "during \(number)"]
        }
        await eventually("all events") { reader.texts == expected }
        #expect(reader.load == 1)
        #expect(follows.first == "{}")
    }

    @Test func aSecondReaderEndsTheFirstOne() async {
        relay.write("a", topic: topic)
        let first = await open()
        await eventually("snapshot") { first.texts == ["a"] }
        let second = Reader(await session.contents())
        await eventually("the first one ends") { first.hasEnded }
        await eventually("the second one reads") { second.texts == ["a"] }
        relay.write("b", topic: topic)
        await eventually("event") { second.texts == ["a", "b"] }
        #expect(first.texts == ["a"])
        #expect(!second.hasEnded)
    }

    @Test func expiredContentGivesANewSnapshotWithNoGap() async {
        relay.write("a", topic: topic)
        let reader = await open()
        await eventually("snapshot") { reader.texts == ["a"] }
        relay.dropStream()
        for text in ["b", "c"] { relay.write(text, topic: topic) }
        relay.expireFrames()
        relay.expireLog(topic)
        await reaches(.waiting(.unreachable))
        // The first try finds the expired id. The second one starts a new session.
        await eventually("connected") {
            await client.start()
            return await client.states().first { _ in true } == .connected
        }
        await eventually("new snapshot") { reader.texts == ["a", "b", "c"] }
        relay.write("d", topic: topic)
        await eventually("event") { reader.texts == ["a", "b", "c", "d"] }
        #expect(!reader.hasEnded)
    }

    @Test func aGapLoadsANewSnapshot() async {
        relay.write("a", topic: topic)
        let reader = await open()
        await eventually("snapshot") { reader.texts == ["a"] }
        relay.write("gap", topic: topic)
        await eventually("new snapshot") { reader.texts == ["a", "gap"] && reader.load == 2 }
        relay.write("b", topic: topic)
        await eventually("event") { reader.texts == ["a", "gap", "b"] }
        #expect(follows == ["{}", "{}"])
    }

    @Test func gapsWithNoGoodEventEnd() async {
        let reader = await open()
        await eventually("snapshot") { reader.texts == [] }
        for number in 1...2 {
            relay.write("gap \(number)", topic: topic)
            await eventually("load") { reader.load == number + 1 }
        }
        relay.write("gap 3", topic: topic)
        await eventually("end") { reader.failure == .badEvent }
        #expect(follows.count == 3)
    }

    @Test func anUnreadableSnapshotEnds() async {
        relay.write("unreadable", topic: topic)
        let reader = await open()
        await eventually("end") { reader.failure == .badEvent }
        #expect(follows.count == 1)
    }

    @Test func aReloadGivesASnapshotWithItsNumber() async {
        relay.write("a", topic: topic)
        let reader = await open()
        await eventually("snapshot") { reader.texts == ["a"] }
        let first = await session.reload()
        let second = await session.reload()
        #expect(second == first + 1)
        await eventually("reloaded") { reader.load == second && reader.texts == ["a"] }
        relay.write("b", topic: topic)
        await eventually("event") { reader.texts == ["a", "b"] }
    }

    @Test func aReloadWhileOfflineWaitsForTheConnection() async {
        relay.write("a", topic: topic)
        let reader = await open()
        await eventually("snapshot") { reader.texts == ["a"] }
        relay.dropStream()
        await reaches(.waiting(.unreachable))
        let number = await session.reload()
        relay.write("b", topic: topic)
        await client.start()
        await eventually("reloaded") { reader.load == number && reader.texts == ["a", "b"] }
    }

    @Test func eventsBeforeTheSnapshotDoNotCount() async {
        let reader = await open()
        await eventually("snapshot") { reader.texts == [] }
        relay.hold = { try? await Task.sleep(for: .milliseconds(50)) }
        let number = await session.reload()
        for text in 1...9 { relay.write("\(text)", topic: topic) }
        await eventually("reloaded") { reader.load == number && reader.texts?.count == 9 }
        #expect(!reader.hasEnded)
        #expect(follows.count == 2)
    }

    @Test func aRefusedChatEndsWithTheReason() async {
        relay.refuse = { $0.type == .chatsFollow ? .refused(code: "not_allowed", reason: "") : nil }
        let reader = await open()
        await eventually("end") { reader.failure == .refused(code: "not_allowed", reason: "") }
    }

    @Test func aTextIsSentOneTimeAlsoWhenTheAnswerIsLost() async {
        let reader = await open()
        await eventually("snapshot") { reader.texts == [] }
        relay.losesAnswers = true
        let sending = Task { try await session.send(.send(ComputerChatText("hello"))) }
        await eventually("sent") { relay.commands.contains { $0.type == .chatsSend } }
        relay.losesAnswers = false
        relay.restartComputer()
        await #expect(throws: RelayFailure.answerLost) { try await sending.value }
        await eventually("connected") {
            await client.start()
            return await client.states().first { _ in true } == .connected
        }
        #expect(relay.commands.filter { $0.type == .chatsSend }.count == 1)
    }

    @Test(arguments: [
        (#"{"text":"look","media_ids":["f1","f2"]}"#, ["f1", "f2"]), (#"{"text":"look"}"#, []),
    ])
    func aTakeBackReturnsItsFiles(_ body: String, _ mediaIDs: [String]) async throws {
        let reader = await open()
        await eventually("snapshot") { reader.texts == [] }
        relay.bodies[.chatsTakeBack] = body
        #expect(try await session.send(.takeBack(messageID: "m1")) == mediaIDs)
        #expect(try await session.send(.send(ComputerChatText("hello"))) == [])
    }

    /// Only the lost answer has the ids.
    @Test func aLostTakeBackReturnsNoFiles() async throws {
        let reader = await open()
        await eventually("snapshot") { reader.texts == [] }
        relay.losesAnswers = true
        relay.status = #"{"state":"done","code":"ok"}"#
        let taking = Task { try await session.send(.takeBack(messageID: "m1")) }
        await eventually("sent") { relay.commands.contains { $0.type == .chatsTakeBack } }
        relay.restartComputer()
        #expect(try await taking.value == [])
    }

    /// The answer of the send is lost, and the computer says `status` when the phone asks.
    private func sendWithLostAnswer(status: String) async throws {
        let reader = await open()
        await eventually("snapshot") { reader.texts == [] }
        relay.losesAnswers = true
        relay.status = status
        let sending = Task { try await session.send(.send(ComputerChatText("hello"))) }
        await eventually("sent") { relay.commands.contains { $0.type == .chatsSend } }
        relay.restartComputer()
        try await sending.value
    }

    @Test(arguments: [#"{"state":"done","code":"ok"}"#, #"{"state":"running"}"#])
    func aLostAnswerIsFoundWithTheStatusOfTheCommand(_ status: String) async throws {
        try await sendWithLostAnswer(status: status)
        #expect(relay.commands.filter { $0.type == .chatsSend }.count == 1)
        let sent = try #require(relay.commands.first { $0.type == .chatsSend })
        let asked = try #require(relay.commands.last { $0.type == .commandStatus })
        #expect(String(decoding: asked.body, as: UTF8.self).contains(sent.id))
    }

    @Test(arguments: [
        (#"{"state":"refused","code":"failed","reason":"turn_running"}"#,
            RelayFailure.refused(code: "failed", reason: "turn_running")),
        (#"{"state":"done","code":"result_unknown"}"#, .answerLost),
        (#"{"state":"not_known"}"#, .answerLost),
    ])
    func theStatusSaysWhyACommandDidNotWork(_ status: String, _ failure: RelayFailure) async {
        await #expect(throws: failure) { try await sendWithLostAnswer(status: status) }
        #expect(relay.commands.filter { $0.type == .chatsSend }.count == 1)
    }

    @Test func aStoppedReaderEndsTheFollow() async {
        let reader = await open()
        await eventually("snapshot") { reader.texts == [] }
        reader.stop()
        await eventually("end") { reader.hasEnded }
        let again = Reader(await session.contents())
        await eventually("open again") { again.texts == [] }
        relay.write("a", topic: topic)
        await eventually("event") { again.texts == ["a"] }
    }
}
