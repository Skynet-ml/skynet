import Foundation
import Testing

@testable import SkynetCore

/// The person does not unlock the key.
private struct LockedSigner: RemoteKeySigner {
    struct Locked: Error {}
    let publicKey = RemoteVectors.shared.publicKey("command")
    func signature(for data: Data) async throws -> Data { throw Locked() }
}

/// The relay client with real encryption on both sides.
struct PairedRelaySessionTests {
    private let vectors = RemoteVectors.shared
    private let computer = EncryptedComputer()

    private func makeClient(commandKey: (any RemoteKeySigner)? = nil) throws -> RelayClient {
        let device = try vectors.signer("device")
        let command = try commandKey ?? vectors.signer("command")
        let paired = vectors.pairedComputer
        return RelayClient(route: computer) {
            PairedRelaySession(computer: paired, deviceKey: device, commandKey: command)
        }
    }

    private func reaches(_ state: RelayState, _ client: RelayClient) async {
        await eventually("state \(state)") { await client.states().first { _ in true } == state }
    }

    private func follow(_ client: RelayClient) async -> RelayClient.Updates {
        await client.follow(PairedRelaySession.chatsTopic) {
            try RemoteCommand(.chatsFollowList, body: ["after": $0 ?? "none"])
        }
    }

    private func object(_ data: Data) throws -> NSDictionary? {
        try JSONSerialization.jsonObject(with: data) as? NSDictionary
    }

    @Test func aListStartsWithItsSnapshotAndGetsSignedEvents() async throws {
        await computer.setAnswer { _ in "{\"snapshot\":{\"chats\":[],\"last_event_id\":\"e1\"}}" }
        let client = try makeClient()
        var updates = await follow(client).makeAsyncIterator()
        await client.start()
        guard case .snapshot(let snapshot, _) = try await updates.next() else {
            Issue.record("no snapshot")
            return
        }
        #expect(try object(snapshot) == ["chats": [], "last_event_id": "e1"])
        try await computer.events("{\"type\":\"list.removed\",\"event_id\":\"e2\",\"chat_id\":\"c\"}")
        guard case .event(let id, let body) = try await updates.next() else {
            Issue.record("no event")
            return
        }
        #expect(id == "e2")
        #expect(try object(body) == ["type": "list.removed", "event_id": "e2", "chat_id": "c"])

        // The computer starts again. The phone continues from the last event.
        await computer.setAnswer { _ in "{}" }
        await computer.restart()
        await eventually("new follow") { await computer.received.last?.body["after"] == "e2" }
        await client.stop()
    }

    private func output(_ data: String, _ position: Int) -> String {
        "\"terminal_id\":\"t\",\"shell_id\":\"s\",\"position\":\(position),\"data\":\"\(data)\",\"skipped\":0"
    }

    @Test func aTerminalGoesOnAfterItsLastOutput() async throws {
        let (first, opened) = ("{\(output("ab", 2))}", "{\(output("e", 5))}")
        await computer.setAnswer { $0.type == "terminal.open" ? opened : first }
        let client = try makeClient()
        var updates = await client.follow(PairedRelaySession.terminalTopic("t")) {
            try RemoteCommand(.terminalFollow, body: ["terminal_id": "t", "after": $0 ?? "none"])
        }.makeAsyncIterator()
        await client.start()
        guard case .snapshot = try await updates.next() else {
            Issue.record("no snapshot")
            return
        }
        // An output of another terminal and a repeated output go to nobody.
        let other = "{\"type\":\"terminal.output\",\(output("x", 9))}"
            .replacingOccurrences(of: "\"t\"", with: "\"other\"")
        let next = "{\"type\":\"terminal.output\",\(output("cd", 4))}"
        for event in [other, next, next] { try await computer.events(event) }
        guard case .event("s:4", let body) = try await updates.next() else {
            Issue.record("no output")
            return
        }
        #expect(try object(body)?["data"] as? String == "cd")
        // The output of an open terminal can also come with the answer of another "open".
        let answer = try await client.send(try RemoteCommand(.terminalOpen, body: ["terminal_id": "t"]))
        #expect(try object(answer)?["data"] as? String == "e")
        guard case .event("s:5", _) = try await updates.next() else {
            Issue.record("no output of the answer")
            return
        }

        await computer.restart()
        await eventually("new follow") { await computer.received.last?.body["after"] == "s:5" }
        guard case .snapshot = try await updates.next() else {
            Issue.record("no second snapshot")
            return
        }
        try await computer.events("{\"type\":\"terminal.ended\",\"terminal_id\":\"t\",\"reason\":\"idle\"}")
        guard case .event(nil, let end) = try await updates.next() else {
            Issue.record("no end")
            return
        }
        #expect(try object(end)?["reason"] as? String == "idle")
        await client.stop()
    }

    @Test func aCommandGetsItsResultOrItsRefusal() async throws {
        let client = try makeClient()
        await client.start()
        await reaches(.connected, client)
        await computer.setAnswer { _ in "{\"ids\":{}}" }
        let send = try RemoteCommand(.chatsSend, chatID: "c", body: ["text": "x"])
        #expect(try await object(client.send(send)) == ["ids": [String: String]()])
        await computer.setAnswer { _ in nil }
        let second = Task { try await client.send(try RemoteCommand(.chatsSend, chatID: "c", body: ["text": "y"])) }
        await eventually("received") { await computer.received.count == 2 }
        try await computer.result(of: await computer.received[1], code: "failed", reason: "turn_running")
        await #expect(throws: RelayFailure.refused(code: "failed", reason: "turn_running")) { try await second.value }
        await client.stop()
    }

    @Test func aFollowerOfTheLimitsGetsWhatTheComputerAllows() async throws {
        let client = try makeClient()
        var before = await client.limitUpdates().makeAsyncIterator()
        await client.start()
        let limits = try #require(await before.next())
        #expect(ComputerPolicy(limits).highestMode == .supervised)
        // A later follower does not wait for the next change.
        var after = await client.limitUpdates().makeAsyncIterator()
        #expect(await after.next() == limits)
        await client.stop()
    }

    @Test func aLockedKeySendsNothing() async throws {
        let client = try makeClient(commandKey: LockedSigner())
        await client.start()
        await reaches(.connected, client)
        await #expect(throws: RelayFailure.locked) {
            try await client.send(try RemoteCommand(.chatsSend, chatID: "c", body: ["text": "x"]))
        }
        #expect(await computer.received.isEmpty)
        await reaches(.connected, client)
        await client.stop()
    }

    @Test func anotherKeyStopsTheClient() async throws {
        await computer.signFinish(with: "device")
        let client = try makeClient()
        await client.start()
        await reaches(.stopped(.keyChanged), client)
        #expect(await computer.received.isEmpty)
    }
}
