import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// The Runs feature on the session of the signed-in person. It belongs to one sign-in: after a sign-out,
/// or a new sign-in, it sends nothing and answers with a refusal.
public struct SignedInRunsConnection: RunsConnection {
    /// The server sends a comment every 15 seconds, so a longer silence is a dead connection.
    private static let streamTimeout: TimeInterval = 45

    private let client: SignedInClient
    private let streams: any EventStreamConnection
    private let baseURL: URL

    /// - Parameter baseURL: The fixed API host of the app variant.
    public init(client: SignedInClient, streams: any EventStreamConnection, baseURL: URL) {
        self.client = client
        self.streams = streams
        self.baseURL = baseURL
    }

    /// `SignedInClient` repeats a call only when the server refused its token before it did any work.
    public func send(_ request: RunsRequest) async throws -> RunsResponse {
        do {
            let response = try await client.send(
                SessionRequest(method: request.method.rawValue, path: request.target))
            return RunsResponse(status: response.status, body: response.body)
        } catch {
            throw Self.failure(error)
        }
    }

    public func events(_ request: RunsRequest) async throws -> AsyncThrowingStream<RunsServerEvent, any Error> {
        let events: EventStream
        do {
            events = try await open(request)
        } catch {
            throw Self.failure(error)
        }
        return AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    for try await event in events {
                        let id = event.lastEventID.isEmpty ? nil : event.lastEventID
                        continuation.yield(RunsServerEvent(name: event.name, data: Data(event.data.utf8), id: id))
                    }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: Self.failure(error))
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    private func open(_ request: RunsRequest) async throws -> EventStream {
        let token = try await client.accessToken()
        do {
            return try await open(request, token: token)
        } catch EventStreamError.status(401) {
            // The error of a stream has no code. A revoked link shows itself in the answer to the refresh.
            let renewed = try await client.accessToken(replacing: token, code: nil)
            return try await open(request, token: renewed)
        }
    }

    private func open(_ request: RunsRequest, token: String) async throws -> EventStream {
        let signed = SessionRequest(
            method: request.method.rawValue, path: request.target,
            headers: ["Authorization": "Bearer \(token)"], timeout: Self.streamTimeout)
        return try await streams.open(URLSessionTransport.urlRequest(signed, baseURL: baseURL))
    }

    /// Only a `URLError` is about the network. Each other error must not read as "offline".
    static func failure(_ error: any Error) -> any Error {
        switch error {
        case is RunFailure, is CancellationError: error
        case is URLError: RunFailure.unreachable
        case SessionError.signedOut: RunFailure.refused(status: 401, code: nil)
        case SessionError.server(let status, let code): RunFailure.refused(status: status, code: code)
        case EventStreamError.status(let status): RunFailure.refused(status: status, code: nil)
        default: RunFailure.unreadable
        }
    }
}
