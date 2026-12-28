import Foundation

/// The notification calls on the session of the phone. Each call uses only the sign-in that it names: after
/// that session ends it throws `SessionError.signedOut`, also when another person is signed in.
public struct SignedInNotificationTransport: NotificationTransport {
    private let session: PhoneSession
    private let transport: any SessionTransport

    public init(session: PhoneSession, transport: any SessionTransport) {
        self.session = session
        self.transport = transport
    }

    public func send(_ request: SessionRequest, as account: SessionAccount) async throws -> Data {
        let client = SignedInClient(account: account, session: session, transport: transport)
        let response = try await limited(to: request.timeout) { try await client.send(request) }
        guard (200..<300).contains(response.status) else {
            throw NotificationTransportError.status(response.status)
        }
        return response.body
    }
}

/// Ends after `seconds`, or at once when the caller is cancelled, and does not wait for `call`. A call can wait
/// for a token refresh that others share: a cancel does not stop that one, and a sign-out must not wait for it.
private func limited<Value: Sendable>(
    to seconds: TimeInterval, _ call: @escaping @Sendable () async throws -> Value
) async throws -> Value {
    let (answers, continuation) = AsyncThrowingStream.makeStream(of: Value.self)
    let work = Task {
        do {
            continuation.yield(try await call())
        } catch {
            continuation.finish(throwing: error)
        }
    }
    let clock = Task {
        try await Task.sleep(for: .seconds(seconds))
        continuation.finish(throwing: URLError(.timedOut))
    }
    defer {
        work.cancel()
        clock.cancel()
    }
    for try await answer in answers { return answer }
    // A cancel ends the stream without an answer.
    throw CancellationError()
}
