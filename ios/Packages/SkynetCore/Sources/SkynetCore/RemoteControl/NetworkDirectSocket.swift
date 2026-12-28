#if canImport(Network)
import CryptoKit
import Foundation
import Network
import Security

/// The real direct socket.
///
/// It uses Network.framework, not URLSession: App Transport Security does not let URLSession
/// accept a self-made certificate, and from iOS 17 it blocks an IP address without an exception.
/// Neither rule applies here, so the key check below is the only check of the certificate.
/// Sources: Apple, "NSAppTransportSecurity", "NSAllowsLocalNetworking", TN3151 and TN3179.
public final class NetworkDirectSocket: DirectSocket, @unchecked Sendable {
    private let address: ComputerAddress
    private let queue = DispatchQueue(label: "com.skynetml.ios.direct-socket")
    private let lock = NSLock()
    private var connection: NWConnection?
    /// The pings that wait. The next one can start before the answer of the last one.
    private var pongs: [UUID: Once] = [:]
    private var isClosed = false

    public init(address: ComputerAddress) {
        self.address = address
    }

    public func open(accepts: @escaping @Sendable (Data) -> Bool) async throws {
        guard let url = URL(string: "wss://\(address.host):\(address.port)/direct") else { throw RouteProblem.noAnswer }
        let connection = NWConnection(to: .url(url), using: parameters(accepts))
        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, any Error>) in
            let once = Once(continuation)
            connection.stateUpdateHandler = { [weak connection] state in
                switch state {
                case .ready:
                    once.finish(nil)
                case .waiting(let error):
                    // iOS also reports this while its question is on the screen (TN3179).
                    // `RoutedRelay` finds out which one it is.
                    let isRefused = connection?.currentPath?.unsatisfiedReason == .localNetworkDenied
                    once.finish(isRefused ? RouteProblem.localAccessRefused : error)
                case .failed(let error):
                    once.finish(error)
                case .cancelled:
                    once.finish(CancellationError())
                default:
                    break
                }
            }
            let canStart = lock.withLock {
                if !isClosed { self.connection = connection }
                return !isClosed
            }
            if canStart { connection.start(queue: queue) } else { once.finish(CancellationError()) }
        }
    }

    private func parameters(_ accepts: @escaping @Sendable (Data) -> Bool) -> NWParameters {
        let tls = NWProtocolTLS.Options()
        let security = tls.securityProtocolOptions
        sec_protocol_options_set_min_tls_protocol_version(security, .TLSv13)
        // A resumed session would skip the key check.
        sec_protocol_options_set_tls_resumption_enabled(security, false)
        sec_protocol_options_set_verify_block(security, { _, secTrust, complete in
            let trust = sec_trust_copy_ref(secTrust).takeRetainedValue()
            guard let chain = SecTrustCopyCertificateChain(trust) as? [SecCertificate],
                let certificate = chain.first,
                let key = SecCertificateCopyKey(certificate),
                let bytes = SecKeyCopyExternalRepresentation(key, nil) as Data?,
                let info = DirectKey.publicKeyInfo(p256: bytes)
            else { return complete(false) }
            complete(accepts(Data(SHA256.hash(data: info))))
        }, queue)

        let webSocket = NWProtocolWebSocket.Options()
        webSocket.autoReplyPing = true
        webSocket.maximumMessageSize = DirectRoute.maxMessageBytes

        let parameters = NWParameters(tls: tls)
        parameters.preferNoProxies = true
        parameters.defaultProtocolStack.applicationProtocols.insert(webSocket, at: 0)
        return parameters
    }

    public func send(_ message: Data) async throws {
        try await send(message, NWProtocolWebSocket.Metadata(opcode: .text))
    }

    private func send(_ message: Data?, _ metadata: NWProtocolWebSocket.Metadata) async throws {
        let connection = try current()
        let context = NWConnection.ContentContext(identifier: "message", metadata: [metadata])
        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, any Error>) in
            connection.send(
                content: message, contentContext: context, isComplete: true,
                completion: .contentProcessed { error in
                    if let error { continuation.resume(throwing: error) } else { continuation.resume() }
                })
        }
    }

    public func receive() async throws -> Data {
        let connection = try current()
        return try await withCheckedThrowingContinuation { continuation in
            connection.receiveMessage { content, context, _, error in
                let metadata = context?.protocolMetadata(definition: NWProtocolWebSocket.definition)
                let opcode = (metadata as? NWProtocolWebSocket.Metadata)?.opcode
                if let content, error == nil, opcode == .binary || opcode == .text {
                    continuation.resume(returning: content)
                } else {
                    continuation.resume(throwing: error ?? NWError.posix(.ECONNRESET))
                }
            }
        }
    }

    public func ping() async throws {
        let metadata = NWProtocolWebSocket.Metadata(opcode: .ping)
        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, any Error>) in
            let once = Once(continuation)
            let id = UUID()
            metadata.setPongHandler(queue) { [weak self] error in
                self?.lock.withLock { _ = self?.pongs.removeValue(forKey: id) }
                once.finish(error)
            }
            let isOpen = lock.withLock {
                if !isClosed { pongs[id] = once }
                return !isClosed
            }
            guard isOpen else { return once.finish(CancellationError()) }
            Task {
                do { try await send(Data("ping".utf8), metadata) } catch { once.finish(error) }
            }
        }
    }

    public func close() {
        let (connection, pongs) = lock.withLock {
            isClosed = true
            defer { (self.connection, self.pongs) = (nil, [:]) }
            return (self.connection, self.pongs)
        }
        connection?.cancel()
        for pong in pongs.values { pong.finish(CancellationError()) }
    }

    private func current() throws -> NWConnection {
        guard let connection = lock.withLock({ connection }) else { throw CancellationError() }
        return connection
    }
}

/// Resumes a continuation one time. Network.framework can report more than one state.
private final class Once: @unchecked Sendable {
    private let lock = NSLock()
    private var continuation: CheckedContinuation<Void, any Error>?

    init(_ continuation: CheckedContinuation<Void, any Error>) { self.continuation = continuation }

    func finish(_ error: (any Error)?) {
        let continuation = lock.withLock {
            defer { self.continuation = nil }
            return self.continuation
        }
        if let error { continuation?.resume(throwing: error) } else { continuation?.resume() }
    }
}

/// Reports the network of the phone at the start and after each change.
public enum NetworkChanges {
    /// The value names a network well enough to remember its last good route. Two networks with
    /// the same value cost at most one try of 2 seconds. Nothing means no network.
    public static func names() -> AsyncStream<String?> {
        AsyncStream { continuation in
            let monitor = NWPathMonitor()
            monitor.pathUpdateHandler = { path in
                let parts = path.availableInterfaces.map(\.name) + path.gateways.map { "\($0)" }
                continuation.yield(path.status == .satisfied ? parts.joined(separator: " ") : nil)
            }
            continuation.onTermination = { _ in monitor.cancel() }
            monitor.start(queue: DispatchQueue(label: "com.skynetml.ios.network-changes"))
        }
    }
}
#endif
