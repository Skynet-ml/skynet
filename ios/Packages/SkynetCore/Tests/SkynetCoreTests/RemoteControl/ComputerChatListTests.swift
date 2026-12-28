import Foundation
import Testing

@testable import SkynetCore

private func chat(_ id: String, _ state: String = "idle", at time: Int = 1) -> String {
    #"{"chat_id":"\#(id)","title":"Title \#(id)","state":"\#(state)","updated_at":\#(time)}"#
}

@Suite(.timeLimit(.minutes(1))) struct ComputerChatListTests {
    private let vectors = RemoteVectors.shared
    private let computer = EncryptedComputer()

    private func makeClient() throws -> RelayClient {
        let device = try vectors.signer("device")
        let command = try vectors.signer("command")
        let paired = vectors.pairedComputer
        return RelayClient(route: computer) {
            PairedRelaySession(computer: paired, deviceKey: device, commandKey: command)
        }
    }

    private func answer(first: String, page: String?) async {
        await computer.setAnswer { command in
            command.body["cursor"] == nil ? "{\"snapshot\":{\"chats\":[\(first)],\"last_event_id\":\"e1\",\"next_cursor\":\"p2\"}}" : page
        }
    }

    @Test func thePagesAndTheEventsMakeOneList() async throws {
        await answer(first: chat("a", "working", at: 3), page: "{\"chats\":[\(chat("b", "needs_you", at: 2))]}")
        let client = try makeClient()
        var lists = client.chatLists().makeAsyncIterator()
        await client.start()
        let first = try #require(try await lists.next())
        #expect(first.map(\.id) == ["a", "b"])
        #expect(first.map(\.state) == [.working, .needsYou])

        try await computer.events(#"{"type":"list.changed","event_id":"e2","chat":\#(chat("b", "new_state", at: 9))}"#)
        let second = try #require(try await lists.next())
        #expect(second.map(\.id) == ["b", "a"])
        #expect(second[0].state == .idle)

        try await computer.events(#"{"type":"list.removed","event_id":"e3","chat_id":"b"}"#)
        #expect(try await lists.next()?.map(\.id) == ["a"])
        await client.stop()
    }

    /// Without the second page the list would stay short, because the computer sends only changes.
    @Test func aConnectionThatEndsBetweenTwoPagesStartsTheListAgain() async throws {
        await answer(first: chat("a", at: 3), page: nil)
        let client = try makeClient()
        var lists = client.chatLists().makeAsyncIterator()
        await client.start()
        await eventually("The phone asks for the page") { await computer.received.last?.body["cursor"] == "p2" }
        await answer(first: chat("a", at: 3), page: "{\"chats\":[\(chat("b"))]}")
        await computer.restart()
        #expect(try await lists.next()?.map(\.id) == ["a", "b"])
        await client.stop()
    }
}
