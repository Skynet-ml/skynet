import Foundation
import Testing

@testable import SkynetCore

/// The Swift side of `contracts/chat-stream`. The server and the web tests read the same files.
@Suite struct ChatContractTests {
    @Test(arguments: ChatFixture.all)
    func aRecordedStreamGivesTheExpectedTranscript(_ fixture: ChatFixture) throws {
        var chat = ChatTranscript()
        chat.startTurn(fixture.userMessage)
        for (index, event) in fixture.log.enumerated() {
            chat.apply(try #require(ChatFrame(event)).event)
            for checkpoint in fixture.checkpoints where checkpoint.afterEvents == index + 1 {
                #expect(chat.neutral == checkpoint.transcript, "after \(index + 1) events")
            }
            if index + 1 == fixture.stopAfter { chat.stop() }
        }
        chat.loseConnection()
        #expect(chat.neutral == fixture.transcript)
    }

    @Test func theLogFollowsTheIDRules() {
        #expect(ChatFixture.named("no_ids").log.count == 8)
        #expect(ChatFixture.named("log_ids").events.count == 10)
        #expect(ChatFixture.named("log_ids").log.map(\.lastEventID) == (1...8).map { "5f0c5f0c5f0c5f0c:\($0)" })
    }

    /// The app words the failure of the user's own key with these.
    @Test func anErrorKeepsItsParameters() throws {
        var chat = ChatTranscript()
        chat.startTurn("Fix the test")
        for event in ChatFixture.named("own_key_error").log { chat.apply(try #require(ChatFrame(event)).event) }
        #expect(chat.errorParameters == ["provider": .string("openai"), "reason": .string("invalid key")])
    }

    /// Every event of the contract has a type. Only the names that the contract keeps free are unknown.
    @Test(arguments: ChatFixture.all)
    func onlyFreeNamesAreUnknown(_ fixture: ChatFixture) throws {
        for event in fixture.events {
            let frame = try #require(ChatFrame(event))
            if case let .unknown(name, _) = frame.event { #expect(name.hasPrefix("x_")) }
            #expect(frame.unknownFields.keys.allSatisfy { $0.hasPrefix("x_") }, "\(event.name)")
        }
    }

    @Test func anUnknownEventAndAnUnknownFieldAreKept() throws {
        let events = ChatFixture.named("unknown").events
        let frames = events.compactMap { ChatFrame($0) }
        #expect(frames.count == events.count)
        #expect(frames[0].unknownFields == ["x_colour": .string("blue")])
        #expect(frames[1].event == .unknown(name: "x_future_event", data: ["value": .integer(1)]))
    }

    @Test func aKnownEventWithoutItsFieldIsUnknownAndChangesNothing() throws {
        let frame = try #require(ChatFrame(id: nil, event: "message_patch", data: #"{"text":"renamed"}"#))
        #expect(frame.event == .unknown(name: "message_patch", data: ["text": .string("renamed")]))
        var chat = ChatTranscript()
        chat.startTurn("Hi")
        let before = chat
        chat.apply(frame.event)
        #expect(chat == before)
        #expect(ChatFrame(id: nil, event: "message_patch", data: "no json") == nil)
    }

    @Test func aCompactionGoesOnTheFirstMessageThatStays() throws {
        var chat = ChatTranscript(messages: [
            ChatMessage(role: .user, text: "one", id: 1), ChatMessage(role: .assistant, text: "two", id: 2),
            ChatMessage(role: .user, text: "three", id: 3), ChatMessage(role: .assistant, text: "four", id: 4),
        ])
        chat.startTurn("five")
        let data = #"{"summary":"s","reason":"threshold","summarized_turns":2,"kept_turns":2}"#
        chat.apply(try #require(ChatFrame(id: 1, event: "compaction", data: data)).event)
        #expect(chat.messages.map { $0.compaction?.summary } == [nil, nil, "s", nil, nil, nil])
    }

    @Test func liveOutputKeepsOnlyItsNewestPart() throws {
        var call = ChatToolCall(id: "a", tool: "sh", status: .running)
        call.addOutput(String(repeating: "é", count: ChatToolCall.outputLimit))
        call.addOutput("end")
        #expect(call.output.utf16.count == ChatToolCall.outputLimit)
        #expect(call.output.hasSuffix("éend"))
    }
}
