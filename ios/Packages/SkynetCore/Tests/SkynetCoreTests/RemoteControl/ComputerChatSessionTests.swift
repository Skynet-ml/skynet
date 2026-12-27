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

    mutating func apply(id: String, _ event: Data) throws {
        let text = String(decoding: event, as: UTF8.self)
        if text.hasPrefix("gap") { throw RelayFailure.badEvent }
        transcript.append(text)
    }
}

private struct TextEncoder: ComputerChatEncoding {
    let topic = "chat 1"

    func follow(after lastEventID: String?) -> RelayCommand {
        RelayCommand(type: "follow", body: Data("\(topic)@\(lastEventID ?? "")".utf8))
    }

    func command(for action: ComputerChatAction) throws -> RelayCommand {
        guard case .send(let text) = action else { return RelayCommand(type: "other", body: Data()) }
        return RelayCommand(type: "send_text", body: Data(text.text.utf8))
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
        session = ComputerChatSession(relay: client, encoder: TextEncoder(), reducer: TextReducer())
    }

    private var follows: [String] {
        relay.commands.filter { $0.type == "follow" }.map { String(decoding: $0.body, as: UTF8.self) }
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
        #expect(follows.first == "chat 1@")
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
        #expect(follows == ["chat 1@", "chat 1@"])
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
        relay.refuse = { $0.type == "follow" ? .refused(code: "not_allowed") : nil }
        let reader = await open()
        await eventually("end") { reader.failure == .refused(code: "not_allowed") }
    }

    @Test func aTextIsSentOneTimeAlsoWhenTheAnswerIsLost() async {
        let reader = await open()
        await eventually("snapshot") { reader.texts == [] }
        relay.losesAnswers = true
        let sending = Task { try await session.send(.send(ComputerChatText("hello"))) }
        await eventually("sent") { relay.commands.contains { $0.type == "send_text" } }
        relay.losesAnswers = false
        relay.restartComputer()
        await #expect(throws: RelayFailure.answerLost) { try await sending.value }
        await eventually("connected") {
            await client.start()
            return await client.states().first { _ in true } == .connected
        }
        #expect(relay.commands.filter { $0.type == "send_text" }.count == 1)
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
