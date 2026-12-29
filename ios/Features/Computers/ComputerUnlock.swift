import Foundation

/// Knows for which computer the command key is open. This ends after 5 minutes at most, also
/// while the app stays open, and when the phone locks.
@MainActor
final class ComputerUnlock {
    static let lifetime = Duration.seconds(5 * 60)

    private let key: any ComputerKeyUnlocking
    private let now: () -> ContinuousClock.Instant
    private let sleep: @Sendable (Duration) async throws -> Void
    private var open: (computerID: String, end: ContinuousClock.Instant)?
    private var timer: Task<Void, Never>?
    private var locks = 0
    private var questions = 0
    /// The question that is open now.
    private var asking: (computerID: String, answer: Task<Void, any Error>)?

    init(
        key: any ComputerKeyUnlocking,
        now: @escaping () -> ContinuousClock.Instant = { .now },
        sleep: @escaping @Sendable (Duration) async throws -> Void = { try await Task.sleep(for: $0) }
    ) {
        self.key = key
        self.now = now
        self.sleep = sleep
    }

    /// Checks the time too, because a timer does not run while the app is suspended.
    func isOpen(_ computerID: String) -> Bool {
        guard let open, open.computerID == computerID else { return false }
        return now() < open.end
    }

    /// Asks the person, but not when the key is still open. A call during an open question for the
    /// same computer waits for its answer.
    func unlock(_ computerID: String) async throws {
        if isOpen(computerID) { return }
        let answer: Task<Void, any Error>
        if let asking, asking.computerID == computerID {
            answer = asking.answer
        } else {
            lock()
            questions += 1
            answer = Task { [question = questions, before = locks] in
                defer { if question == questions { asking = nil } }
                try await ask(computerID, question: question, before: before)
            }
            asking = (computerID, answer)
        }
        try await answer.value
        // The phone can lock between the answer and this call.
        guard isOpen(computerID) else { throw UnlockFailure.cancelled }
    }

    private func ask(_ computerID: String, question: Int, before: Int) async throws {
        guard before == locks else { throw UnlockFailure.cancelled }
        // The time counts from the question, so that the key is never open for longer.
        let end = now().advanced(by: Self.lifetime)
        try await key.unlock(computerID)
        guard before == locks, now() < end else {
            // After a newer question the key belongs to another computer.
            if question == questions { key.lock() }
            throw UnlockFailure.cancelled
        }
        open = (computerID, end)
        timer = Task { [sleep, left = now().duration(to: end)] in
            guard (try? await sleep(left)) != nil, !Task.isCancelled else { return }
            lock()
        }
    }

    /// Call this when the phone locks, and at sign-out.
    func lock() {
        locks += 1
        timer?.cancel()
        open = nil
        asking = nil
        key.lock()
    }
}
