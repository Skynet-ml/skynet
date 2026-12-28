import Foundation

/// The run setup on the session of the signed-in person. It belongs to one sign-in: after a sign-out,
/// or a new sign-in, it sends nothing and answers with a refusal.
public struct SignedInRunSetupConnection: RunSetupConnection {
    private let client: SignedInClient

    public init(client: SignedInClient) {
        self.client = client
    }

    /// `SignedInClient` repeats a call only when the server refused its token before it did any work.
    /// The repeat has the same `Idempotency-Key`.
    public func send(_ request: RunSetupRequest) async throws -> RunSetupResponse {
        do {
            let response = try await client.send(
                SessionRequest(
                    method: request.method.rawValue, path: request.target, body: request.body,
                    headers: request.idempotencyKey.map { ["Idempotency-Key": $0] } ?? [:],
                    timeout: request.timeout))
            return RunSetupResponse(status: response.status, body: response.body)
        } catch {
            throw Self.failure(error)
        }
    }

    /// Only a `URLError` is about the network. A cancelled call can still reach the server.
    static func failure(_ error: any Error) -> RunSetupFailure {
        switch error {
        case let failure as RunSetupFailure: failure
        case is URLError, is CancellationError: .unreachable
        case SessionError.signedOut: .refused(status: 401, code: nil)
        case SessionError.server(let status, let code): .refused(status: status, code: code)
        default: .unreadable
        }
    }
}
