import Foundation

/// The clock of the Runs models. Tests replace it.
public struct RunPace: Sendable {
    var now: @Sendable () -> Date
    var sleep: @Sendable (_ seconds: Double) async throws -> Void

    public static let live = RunPace(now: { Date() }, sleep: { try await Task.sleep(for: .seconds($0)) })

    /// The longest wait for a value that no stream sends, such as "this run can pause now".
    static let quietReload: TimeInterval = 10

    /// Waits until `backoff` allows the next request. It returns false when the task was cancelled.
    func wait(for backoff: RunBackoff) async -> Bool {
        let seconds = backoff.delay(at: now())
        guard seconds > 0 else { return true }
        do { try await sleep(seconds) } catch { return false }
        return true
    }
}

/// The growing delay between requests that fail or streams that end one after the other.
struct RunBackoff {
    private var failures = 0
    private var notBefore = Date.distantPast

    func delay(at now: Date) -> Double { max(0, notBefore.timeIntervalSince(now)) }

    /// The delays are the same as on the web: 1, 2, 4, 8 and then 15 seconds.
    mutating func failed(at now: Date) {
        notBefore = now.addingTimeInterval(min(15, pow(2, Double(min(failures, 4)))))
        failures += 1
    }

    /// A stream that stayed open for some time worked. One event is no proof: a stream can send one
    /// and end, again and again.
    mutating func streamEnded(openedAt: Date, now: Date) {
        if now.timeIntervalSince(openedAt) >= RunPace.quietReload { self = RunBackoff() }
        failed(at: now)
    }
}

/// A part of a page that loads on its own. It keeps the last value when a new load fails.
public struct RunPart<Value: Sendable & Equatable>: Sendable, Equatable {
    public internal(set) var value: Value?
    public internal(set) var isLoading = false
    public internal(set) var failure: RunFailure?
}

public enum RunPhase: Sendable, Equatable {
    case loading
    case ready
    /// The first load failed and there is nothing to show.
    case failed(RunFailure)
    /// The run does not exist, or it is not the person's own.
    case notFound
}

/// A control that did not take effect.
public struct RunControlNotice: Sendable, Equatable {
    public let runID: String
    public let control: RunControl
    public let problem: RunControlProblem
}
