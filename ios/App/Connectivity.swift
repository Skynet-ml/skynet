import Observation
#if canImport(Network)
import Network
#endif

/// Tells if the phone has a network. The banner uses it; a call must still handle its own failure.
@MainActor @Observable
final class Connectivity {
    private(set) var isOffline = false

    /// Follows the changes until the task ends.
    func follow(_ isOnline: some AsyncSequence<Bool, Never>) async {
        for await value in isOnline { isOffline = !value }
    }

    #if canImport(Network)
    nonisolated static func changes() -> AsyncStream<Bool> {
        AsyncStream { continuation in
            let monitor = NWPathMonitor()
            monitor.pathUpdateHandler = { continuation.yield($0.status == .satisfied) }
            continuation.onTermination = { _ in monitor.cancel() }
            monitor.start(queue: .global(qos: .utility))
        }
    }
    #endif
}
