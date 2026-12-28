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
