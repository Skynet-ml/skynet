import Foundation

/// The clock of the Runs models. Tests replace it.
public struct RunPace: Sendable {
    var now: @Sendable () -> Date
    var sleep: @Sendable (_ seconds: Double) async throws -> Void

    public static let live = RunPace(now: { Date() }, sleep: { try await Task.sleep(for: .seconds($0)) })

    /// The longest wait for a value that no stream sends, such as "this run can pause now".
    static let quietReload: TimeInterval = 10

    /// The wait before a stream connects again, the same as on the web.
    static func retryDelay(_ attempt: Int) -> Double {
        min(15, pow(2, Double(min(attempt, 4))))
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
