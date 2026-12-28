import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

public typealias EventStream = AsyncThrowingStream<ServerSentEvent, any Error>

/// Opens an event stream. Tests use a fake one.
public protocol EventStreamConnection: Sendable {
    /// Returns when the server accepts the request and sends the first body byte, before the first event.
    /// A server that is silent before its first event must send a comment first. A screen must not wait
    /// for this return to show that the request went out.
    /// The request stops when the reader stops or its task is cancelled.
    func open(_ request: URLRequest) async throws -> EventStream
}

public enum EventStreamError: Error, Equatable {
    /// The status is not 200. A redirect also arrives here, because no redirect is followed. `code` is the stable
    /// code of the server, when its answer has one. The server's text is not for a person, so it stays out.
    case status(Int, code: String? = nil)
    /// The response is not `text/event-stream`. A short JSON answer has its body here.
    case contentType(String?, body: Data = Data())
}

extension EventStreamError {
    /// The same error with what the short JSON `body` of the answer says.
    public func with(body: Data) -> Self {
        switch self {
        case .status(let status, _): .status(status, code: ServerProblem(body: body).code)
        case .contentType(let type, _): .contentType(type, body: body)
        }
    }
}

/// Throws when `response` is not an open event stream.
public func checkEventStreamResponse(_ response: URLResponse) throws {
    if let status = (response as? HTTPURLResponse)?.statusCode, status != 200 {
        throw EventStreamError.status(status)
    }
    guard response.mimeType?.lowercased() == "text/event-stream" else {
        throw EventStreamError.contentType(response.mimeType)
    }
}

/// Parses `chunks` as they arrive. `onEnd` runs one time, when the stream ends or the reader stops.
public func eventStream<Chunks: AsyncSequence & Sendable>(
    from chunks: Chunks,
    onEnd: @escaping @Sendable () -> Void = {}
) -> EventStream where Chunks.Element: Sequence<UInt8> {
    EventStream { continuation in
        // The reader waits for `isReady`: a handler that is set after the end of the stream never runs.
        let (isReady, ready) = AsyncStream.makeStream(of: Void.self)
        let task = Task {
            for await _ in isReady {}
            do {
                var parser = ServerSentEventParser()
                for try await chunk in chunks {
                    for event in try parser.append(chunk) { continuation.yield(event) }
                }
                continuation.finish()
            } catch {
                continuation.finish(throwing: error)
            }
        }
        continuation.onTermination = { _ in
            task.cancel()
            onEnd()
        }
        ready.finish()
    }
}
