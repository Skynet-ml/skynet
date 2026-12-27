import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// The Chat feature on the session of the signed-in person. It belongs to one sign-in: after a sign-out,
/// or a new sign-in, it sends nothing and answers with a refusal.
public struct SignedInChatConnection: ChatRequestSender, EventStreamConnection {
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
    public func send(_ request: URLRequest) async throws -> (status: Int, body: Data) {
        do {
            let answer = try await client.send(Self.sessionRequest(request, timeout: request.timeoutInterval))
            return (answer.status, answer.body)
        } catch {
            throw Self.failure(error)
        }
    }

    public func open(_ request: URLRequest) async throws -> EventStream {
        do {
            let token = try await client.accessToken()
            do {
                return try await open(request, token: token)
            } catch EventStreamError.status(401) {
                // The error of a stream has no code. A revoked link shows itself in the answer to the refresh.
                // As in `send`, the server refused the token before it did any work.
                let renewed = try await client.accessToken(replacing: token, code: nil)
                return try await open(request, token: renewed)
            }
        } catch let error as EventStreamError {
            // `ChatClient` reads the status.
            throw error
        } catch {
            throw Self.failure(error)
        }
    }

    private func open(_ request: URLRequest, token: String) async throws -> EventStream {
        var signed = try Self.sessionRequest(request, timeout: Self.streamTimeout)
        signed.headers["Authorization"] = "Bearer \(token)"
        return try await streams.open(URLSessionTransport.urlRequest(signed, baseURL: baseURL))
    }

    /// Takes the path and the query. The host of a request with a token is always the host of the app.
    private static func sessionRequest(_ request: URLRequest, timeout: TimeInterval) throws -> SessionRequest {
        guard let url = request.url, let parts = URLComponents(url: url, resolvingAgainstBaseURL: false) else {
            throw ChatFailure.unreadable
        }
        return SessionRequest(
            method: request.httpMethod ?? "GET",
            path: parts.percentEncodedPath + (parts.percentEncodedQuery.map { "?\($0)" } ?? ""),
            body: request.httpBody, headers: request.allHTTPHeaderFields ?? [:], timeout: timeout)
    }

    /// Only a `URLError` is about the network. Each other error must not read as "offline".
    static func failure(_ error: any Error) -> any Error {
        switch error {
        case is ChatFailure, is CancellationError: error
        case is URLError: ChatFailure.unreachable
        case SessionError.signedOut: ChatFailure.refused(status: 401, code: nil)
        case SessionError.server(let status, let code): ChatFailure.refused(status: status, code: code)
        default: ChatFailure.unreadable
        }
    }
}
