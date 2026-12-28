import Foundation
import SkynetCore
import Testing
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

private struct FakeConnection: EventStreamConnection {
    let chunks: AsyncThrowingStream<[UInt8], any Error>
    var onEnd: @Sendable () -> Void = {}

    func open(_ request: URLRequest) async throws -> EventStream {
        eventStream(from: chunks, onEnd: onEnd)
    }
}

private struct ConnectionLost: Error {}

@Suite struct EventStreamConnectionTests {
    private let request = URLRequest(url: URL(string: "https://example.com")!)

    @Test func eventsArriveBeforeTheStreamEnds() async throws {
        let (chunks, server) = AsyncThrowingStream.makeStream(of: [UInt8].self, throwing: (any Error).self)
        var events = try await FakeConnection(chunks: chunks).open(request).makeAsyncIterator()

        server.yield(Array("data: one\n\nda".utf8))
        #expect(try await events.next()?.data == "one")
        server.yield(Array("ta: two\n\n".utf8))
        #expect(try await events.next()?.data == "two")
        server.finish()
        #expect(try await events.next() == nil)
    }

    @Test func aLostConnectionThrows() async throws {
        let (chunks, server) = AsyncThrowingStream.makeStream(of: [UInt8].self, throwing: (any Error).self)
        var events = try await FakeConnection(chunks: chunks).open(request).makeAsyncIterator()
        server.finish(throwing: ConnectionLost())
        await #expect(throws: ConnectionLost.self) { try await events.next() }
    }

    @Test(.timeLimit(.minutes(1))) func cancellationStopsTheRequest() async throws {
        let (chunks, _server) = AsyncThrowingStream.makeStream(of: [UInt8].self, throwing: (any Error).self)
        let (ended, end) = AsyncStream.makeStream(of: Void.self)
        let stream = try await FakeConnection(chunks: chunks, onEnd: { end.finish() }).open(request)
        let reader = Task { for try await _ in stream {} }
        reader.cancel()
        for await _ in ended {}
        withExtendedLifetime(_server) {}
    }

    @Test(arguments: [
        (200, "text/event-stream", nil),
        (200, "Text/Event-Stream; charset=utf-8", nil),
        (200, "text/html", EventStreamError.contentType("text/html")),
        (401, "text/event-stream", .status(401)),
        (307, "text/event-stream", .status(307)),
    ] as [(Int, String, EventStreamError?)])
    func checksTheResponse(status: Int, contentType: String, expected: EventStreamError?) throws {
        let response = try #require(HTTPURLResponse(
            url: request.url!, statusCode: status, httpVersion: nil, headerFields: ["Content-Type": contentType]
        ))
        var thrown: EventStreamError?
        do { try checkEventStreamResponse(response) } catch { thrown = error as? EventStreamError }
        #expect(thrown == expected)
    }

    @Test(arguments: [
        (#"{"detail":"Server text","code":"agent.schedule.running","params":{}}"#, "agent.schedule.running"),
        (#"{"detail":"Server text"}"#, nil), (#"{"code":7}"#, nil), ("<html>", nil), ("", nil),
    ] as [(String, String?)])
    func aRefusalTakesOnlyTheCodeOfItsBody(body: String, code: String?) {
        #expect(EventStreamError.status(409).with(body: Data(body.utf8)) == .status(409, code: code))
    }

    @Test func aShortAnswerKeepsItsBody() {
        let body = Data(#"{"state":"finished"}"#.utf8)
        #expect(EventStreamError.contentType("application/json").with(body: body)
            == .contentType("application/json", body: body))
    }

    /// A short body can end before the caller has the stream.
    @Test(.timeLimit(.minutes(1))) func theEndOfAShortStreamIsReported() async throws {
        for _ in 0..<2000 {
            let (ended, end) = AsyncStream.makeStream(of: Void.self)
            for try await _ in eventStream(from: AsyncStream<[UInt8]> { $0.finish() }, onEnd: { end.yield() }) {}
            var ends = ended.makeAsyncIterator()
            // A lost handler gives `nil`: nothing holds `end` then.
            #expect(await ends.next() != nil)
        }
    }
}
