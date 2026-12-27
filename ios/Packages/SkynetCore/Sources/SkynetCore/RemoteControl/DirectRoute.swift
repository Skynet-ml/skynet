import Foundation

/// Why the direct route does not work. The person sees it in the details of a computer.
public enum RouteProblem: Error, Equatable, Sendable {
    case noAnswer
    /// Another TLS key answered. The phone sent nothing.
    case wrongKey
    /// The phone does not allow this app to use the local network. A socket also throws this while
    /// the question of iOS is open. A `RouteStatus` has it only after the person refused.
    case localAccessRefused
    /// The computer had no list of removed phones for 24 hours. It must reach our server first.
    case serverNeeded
    case failure(RelayFailure)
}

/// One TLS WebSocket to a computer. The app has a real one; tests have a fake one.
public protocol DirectSocket: Sendable {
    /// Connects. It calls `accepts` with the SHA-256 hash of the public key of the computer
    /// before it sends any data after the TLS handshake. When the answer is false, it closes.
    /// It can throw `RouteProblem.localAccessRefused`.
    func open(accepts: @escaping @Sendable (Data) -> Bool) async throws
    func send(_ message: Data) async throws
    func receive() async throws -> Data
    /// Returns when the computer answers.
    func ping() async throws
    /// Ends each call that waits. A call after it throws.
    func close()
}

/// The first two messages on a direct connection. Only `RoutedRelay` and the listener of the
/// computer know them.
public enum DirectChallenge {
    static let purpose = "skynet-remote-direct-v1"

    private struct Question: Decodable { let challenge: Data }
    private struct Answer: Encodable { let phone: String, signature: Data }

    /// The bytes that the device key signs. Each field has its length before it, so two
    /// different lists of fields cannot give the same bytes.
    static func signedBytes(challenge: Data, computerID: String, keyHash: Data) -> Data {
        var bytes = Data()
        for field in [Data(purpose.utf8), challenge, Data(computerID.utf8), keyHash] {
            withUnsafeBytes(of: UInt32(field.count).bigEndian) { bytes.append(contentsOf: $0) }
            bytes.append(field)
        }
        return bytes
    }

    static func read(_ message: Data) throws -> Data {
        let challenge = try JSONDecoder().decode(Question.self, from: message).challenge
        guard (16...64).contains(challenge.count) else { throw RelayFailure.badEvent }
        return challenge
    }

    static func answer(phoneID: String, signature: Data) throws -> Data {
        try JSONEncoder().encode(Answer(phone: phoneID, signature: signature))
    }
}

/// What a direct connection needs to know of a pairing.
public struct DirectIdentity: Sendable {
    let computerID: String
    let phoneID: String
    let sign: @Sendable (Data) throws -> Data

    /// `sign` uses the device key. It never asks the person.
    public init(computerID: String, phoneID: String, sign: @escaping @Sendable (Data) throws -> Data) {
        self.computerID = computerID
        self.phoneID = phoneID
        self.sign = sign
    }
}

/// One connection straight to a computer. The computer makes a new session for each connection,
/// so this value opens only one time.
public actor DirectRoute: RemoteRoute {
    /// The limit of the listener.
    static let maxMessageBytes = 256 * 1024
    static let pingTime = Duration.seconds(15)
    static let pongTime = Duration.seconds(10)

    private let socket: any DirectSocket
    private let keyHash: Data
    private let identity: DirectIdentity
    private let clock: any Clock<Duration>
    private var isUsed = false
    private var isOpen = false
    private(set) var problem: RouteProblem?

    public init(
        socket: any DirectSocket, keyHash: Data, identity: DirectIdentity,
        clock: any Clock<Duration> = ContinuousClock()
    ) {
        self.socket = socket
        self.keyHash = keyHash
        self.identity = identity
        self.clock = clock
    }

    /// The direct connection has no ids of its own. The topics continue from their event ids.
    public func events(after lastEventID: String?) async throws -> AsyncThrowingStream<RelayFrame, any Error> {
        guard !isUsed else { throw RelayFailure.unreachable }
        isUsed = true
        do {
            try await withTaskCancellationHandler {
                try await identify()
            } onCancel: { [socket] in
                socket.close()
            }
            try Task.checkCancellation()
        } catch {
            socket.close()
            problem = problem ?? error as? RouteProblem
            throw RelayFailure(error)
        }
        isOpen = true
        return messages()
    }

    public func post(_ batch: [Data]) async throws {
        guard isOpen else { throw RelayFailure.unreachable }
        guard batch.allSatisfy({ $0.count <= Self.maxMessageBytes }) else { throw RelayFailure.limit }
        for message in batch { try await socket.send(message) }
    }

    /// Checks the key of the computer, then proves which phone this is.
    private func identify() async throws {
        let key = KeyCheck(expected: keyHash)
        do {
            try await socket.open { key.accepts($0) }
        } catch {
            if key.result == false { throw RouteProblem.wrongKey }
            throw error
        }
        // A socket that never asked, for example after a resumed TLS session, is not good.
        guard key.result == true else { throw RouteProblem.wrongKey }
        let challenge = try DirectChallenge.read(try await socket.receive())
        let signature = try identity.sign(
            DirectChallenge.signedBytes(challenge: challenge, computerID: identity.computerID, keyHash: keyHash))
        try await socket.send(DirectChallenge.answer(phoneID: identity.phoneID, signature: signature))
    }

    private func messages() -> AsyncThrowingStream<RelayFrame, any Error> {
        let (stream, continuation) = AsyncThrowingStream<RelayFrame, any Error>.makeStream()
        let reader = Task { [socket] in
            do {
                while true { continuation.yield(RelayFrame(id: nil, body: try await socket.receive())) }
            } catch {
                continuation.finish(throwing: error)
            }
        }
        let heart = Task { [socket, clock] in
            while (try? await clock.sleep(for: Self.pingTime)) != nil {
                let timeout = Task {
                    guard (try? await clock.sleep(for: Self.pongTime)) != nil else { return }
                    socket.close()
                }
                defer { timeout.cancel() }
                do { try await socket.ping() } catch { return socket.close() }
            }
        }
        continuation.onTermination = { [socket] _ in
            reader.cancel()
            heart.cancel()
            socket.close()
        }
        return stream
    }
}

/// Compares the key of the computer. The socket calls it on its own queue.
private final class KeyCheck: @unchecked Sendable {
    private let expected: Data
    private let lock = NSLock()
    private var isAccepted: Bool?

    init(expected: Data) { self.expected = expected }

    /// Nothing before the socket asked.
    var result: Bool? { lock.withLock { isAccepted } }

    func accepts(_ hash: Data) -> Bool {
        lock.withLock {
            let isSame = expected.count == 32 && hash == expected && isAccepted != false
            isAccepted = isSame
            return isSame
        }
    }
}

/// The hash of a TLS key covers its SubjectPublicKeyInfo. Apple gives only the key itself.
enum DirectKey {
    private static let p256Header = Data([
        0x30, 0x59, 0x30, 0x13, 0x06, 0x07, 0x2A, 0x86, 0x48, 0xCE, 0x3D, 0x02, 0x01,
        0x06, 0x08, 0x2A, 0x86, 0x48, 0xCE, 0x3D, 0x03, 0x01, 0x07, 0x03, 0x42, 0x00,
    ])

    /// Takes an uncompressed P-256 key. Each other key gives nothing.
    static func publicKeyInfo(p256 key: Data) -> Data? {
        key.count == 65 && key.first == 0x04 ? p256Header + key : nil
    }
}
