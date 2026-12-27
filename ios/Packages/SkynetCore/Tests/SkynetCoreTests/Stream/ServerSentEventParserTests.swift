import SkynetCore
import Testing

private func parse(_ chunks: [[UInt8]]) throws -> [ServerSentEvent] {
    var parser = ServerSentEventParser()
    return try chunks.flatMap { try parser.append($0) }
}

private func parse(_ text: String) throws -> [ServerSentEvent] {
    try parse([Array(text.utf8)])
}

@Suite struct ServerSentEventParserTests {
    @Test func readsTheShapeOfTheServer() throws {
        let events = try parse(": keep-alive\n\nid: 7\nevent: message_patch\ndata: {\"chunk\": \"שלום\"}\n\n")
        #expect(events == [ServerSentEvent(name: "message_patch", data: "{\"chunk\": \"שלום\"}", lastEventID: "7")])
    }

    @Test(arguments: ["\n", "\r", "\r\n"])
    func everyCutGivesTheSameEvents(lineEnd: String) throws {
        let lines = ["\u{FEFF}event: a", "data: é שלום 👩‍💻", "data: two", "", ": note", "data: last", "", ""]
        let bytes = Array(lines.joined(separator: lineEnd).utf8)
        let expected = [ServerSentEvent(name: "a", data: "é שלום 👩‍💻\ntwo"), ServerSentEvent(data: "last")]

        for cut in 0...bytes.count {
            #expect(try parse([Array(bytes[..<cut]), Array(bytes[cut...])]) == expected, "cut at \(cut)")
        }
        #expect(try parse(bytes.map { [$0] }) == expected)
    }

    @Test func carriageReturnEndsTheEventAtOnce() throws {
        var parser = ServerSentEventParser()
        #expect(try parser.append(Array("data: a\r\n\r".utf8)).count == 1)
        #expect(try parser.append(Array("\ndata: b\r\n\r\n".utf8)) == [ServerSentEvent(data: "b")])
    }

    @Test func removesOnlyOneSpaceAndKeepsColons() throws {
        #expect(try parse("data:  a: b \n\n") == [ServerSentEvent(data: " a: b ")])
    }

    @Test func emptyDataIsAnEventButNoDataIsNot() throws {
        #expect(try parse("data\n\nevent: x\n\ndata:\ndata:\n\n") == [ServerSentEvent(data: ""), ServerSentEvent(data: "\n")])
    }

    @Test func ignoresUnknownFieldsAndASecondByteOrderMark() throws {
        #expect(try parse("Data: a\n\u{FEFF}data: b\nother: c\ndata: d\n\n") == [ServerSentEvent(data: "d")])
    }

    @Test func idStaysUntilTheNextOneAndNullIsIgnored() throws {
        let events = try parse("id: 1\ndata: a\n\nid: 2\u{0}\ndata: b\n\nid\ndata: c\n\n")
        #expect(events.map(\.lastEventID) == ["1", "1", ""])
    }

    @Test func retryTakesOnlyDigits() throws {
        var parser = ServerSentEventParser()
        _ = try parser.append(Array("retry: 1500\nretry: 2s\nretry: -1\nretry:\n".utf8))
        #expect(parser.retryMilliseconds == 1500)
    }

    @Test func dropsAnEventWithoutItsBlankLine() throws {
        #expect(try parse("data: a\n\ndata: b\n") == [ServerSentEvent(data: "a")])
    }

    @Test func replacesInvalidUTF8() throws {
        #expect(try parse([Array("data: a".utf8) + [0xFF] + Array("\n\n".utf8)]) == [ServerSentEvent(data: "a\u{FFFD}")])
    }

    @Test(arguments: ["data: 123456789", ":23456789012", "data: 1\ndata: 2\ndata: 3\ndata: 4\n"])
    func stopsAnEventThatNeverEnds(text: String) {
        var parser = ServerSentEventParser(maximumEventBytes: 10)
        #expect(throws: ServerSentEventParser.EventTooLarge.self) { try parser.append(Array(text.utf8)) }
    }

    @Test func theLimitIsForOneEvent() throws {
        var parser = ServerSentEventParser(maximumEventBytes: 10)
        #expect(try parser.append(Array(String(repeating: "data: 1\n\n", count: 9).utf8)).count == 9)
    }
}
