#if os(macOS)
import Foundation
import Network
import SkynetCore
import Testing

/// Answers each request on the loopback interface with `head`. The test then sends the body in steps.
private final class LocalServer: Sendable {
    let requests: AsyncStream<NWConnection>
    private let listener: NWListener
    private let queue = DispatchQueue(label: "LocalServer")

    init(head: String) throws {
        let parameters = NWParameters.tcp
        parameters.requiredLocalEndpoint = .hostPort(host: "127.0.0.1", port: .any)
        listener = try NWListener(using: parameters)
        let (requests, continuation) = AsyncStream.makeStream(of: NWConnection.self)
        self.requests = requests
        let queue = queue
        listener.newConnectionHandler = { connection in
            connection.start(queue: queue)
            connection.receive(minimumIncompleteLength: 1, maximumLength: 65536) { _, _, _, _ in
                connection.send(content: Data(head.utf8), completion: .contentProcessed { _ in
                    continuation.yield(connection)
                })
            }
        }
    }

    func start() async throws -> URL {
        let port: UInt16 = try await withCheckedThrowingContinuation { continuation in
            listener.stateUpdateHandler = { [listener] state in
                switch state {
                case .ready:
                    listener.stateUpdateHandler = nil
                    continuation.resume(returning: listener.port?.rawValue ?? 0)
                case .failed(let error):
                    listener.stateUpdateHandler = nil
                    continuation.resume(throwing: error)
                default:
                    break
                }
            }
            listener.start(queue: queue)
        }
        return try #require(URL(string: "http://127.0.0.1:\(port)/"))
    }

    func stop() {
        listener.cancel()
    }
}

private func send(_ text: String, on connection: NWConnection) {
    connection.send(content: Data(text.utf8), completion: .contentProcessed { _ in })
}

/// `URLSession` holds the response until the first body byte, so an SSE comment follows the head.
private let streamHead = "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n:\n\n"

@Suite(.timeLimit(.minutes(1))) struct URLSessionEventStreamConnectionTests {
    @Test func textArrivesInSteps() async throws {
        let server = try LocalServer(head: streamHead)
        defer { server.stop() }
        let url = try await server.start()
        var requests = server.requests.makeAsyncIterator()

        var events = try await URLSessionEventStreamConnection().open(URLRequest(url: url)).makeAsyncIterator()
        let connection = try #require(await requests.next())
        // The server sends each step only after the reader has the step before it.
        for step in ["one", "two", "three"] {
            send("data: \(step)\n\n", on: connection)
            #expect(try await events.next()?.data == step)
        }
        connection.cancel()
    }

    @Test func aRedirectIsNotFollowed() async throws {
        let server = try LocalServer(
            head: "HTTP/1.1 307 Temporary Redirect\r\nLocation: http://localhost:1/\r\nContent-Length: 0\r\n\r\n"
        )
        defer { server.stop() }
        var request = URLRequest(url: try await server.start())
        request.setValue("Bearer test", forHTTPHeaderField: "Authorization")
        await #expect(throws: EventStreamError.status(307)) {
            _ = try await URLSessionEventStreamConnection().open(request)
        }
    }

    @Test func aShortJSONAnswerKeepsItsBody() async throws {
        let body = #"{"state":"finished"}"#
        let server = try LocalServer(
            head: "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: \(body.utf8.count)\r\n\r\n\(body)"
        )
        defer { server.stop() }
        let request = URLRequest(url: try await server.start())
        await #expect(throws: EventStreamError.contentType("application/json", body: Data(body.utf8))) {
            _ = try await URLSessionEventStreamConnection().open(request)
        }
    }

    /// The server gives its errors as `application/problem+json`. The code goes on, and the text does not.
    @Test(arguments: [
        ("application/problem+json", #"{"detail":"Server text","code":"billing.byok_key_undecryptable"}"#,
            "billing.byok_key_undecryptable"),
        ("application/json; charset=utf-8", #"{"code":"agent.schedule.running"}"#, "agent.schedule.running"),
        ("application/problem+json", #"{"detail":"Server text"}"#, nil),
        ("text/html", #"{"code":"x"}"#, nil),
    ] as [(String, String, String?)])
    func aRefusalKeepsOnlyItsCode(type: String, body: String, code: String?) async throws {
        let head = "HTTP/1.1 409 Conflict\r\nContent-Type: \(type)\r\nContent-Length: \(body.utf8.count)\r\n\r\n"
        let server = try LocalServer(head: head + body)
        defer { server.stop() }
        let request = URLRequest(url: try await server.start())
        await #expect(throws: EventStreamError.status(409, code: code)) {
            _ = try await URLSessionEventStreamConnection().open(request)
        }
    }

    @Test func cancellationClosesTheConnection() async throws {
        let server = try LocalServer(head: streamHead)
        defer { server.stop() }
        let url = try await server.start()
        var requests = server.requests.makeAsyncIterator()

        let stream = try await URLSessionEventStreamConnection().open(URLRequest(url: url))
        let connection = try #require(await requests.next())
        let reader = Task { for try await _ in stream {} }
        reader.cancel()
        await withCheckedContinuation { closed in
            connection.receive(minimumIncompleteLength: 1, maximumLength: 1) { _, _, _, _ in closed.resume() }
        }
    }
}
#endif
