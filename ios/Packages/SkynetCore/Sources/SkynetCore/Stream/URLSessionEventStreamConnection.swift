#if canImport(Darwin)
import Foundation

/// Reads an event stream with `URLSession`, byte by byte as the data arrives.
public struct URLSessionEventStreamConnection: EventStreamConnection {
    private let session: URLSession

    public init() {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.urlCache = nil
        configuration.httpCookieStorage = nil
        session = URLSession(configuration: configuration)
    }

    public func open(_ request: URLRequest) async throws -> EventStream {
        var request = request
        request.setValue("text/event-stream", forHTTPHeaderField: "Accept")
        let (bytes, response) = try await session.bytes(for: request, delegate: RedirectRefusal())
        let task = bytes.task
        do {
            try checkEventStreamResponse(response)
        } catch let refusal as EventStreamError {
            defer { task.cancel() }
            // The server gives its errors as `application/problem+json`.
            guard ["application/json", "application/problem+json"].contains(response.mimeType?.lowercased()) else {
                throw refusal
            }
            var body = Data()
            do {
                for try await byte in bytes.prefix(65_536) { body.append(byte) }
            } catch {
                // A refusal stays a refusal when its body breaks off. A short answer does not.
                if case .status = refusal { throw refusal }
                throw error
            }
            throw refusal.with(body: body)
        }
        return eventStream(from: bytes.map { CollectionOfOne($0) }, onEnd: { task.cancel() })
    }
}

/// Follows no redirect, so that a bearer token never goes to another host.
private final class RedirectRefusal: NSObject, URLSessionTaskDelegate {
    func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest,
        completionHandler: @escaping @Sendable (URLRequest?) -> Void
    ) {
        completionHandler(nil)
    }
}
#endif
