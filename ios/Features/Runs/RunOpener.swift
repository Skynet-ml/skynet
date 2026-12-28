import Observation
import SkynetCore

extension AppSession {
    /// Shows one run in the Runs tab. For a notification that the person tapped, and for a run that just started.
    func openRun(_ id: String) {
        RunOpener.shared.open(id, for: account)
        tab = .runs
    }
}

/// Keeps the run to open until the Runs tab takes it. The tab can be not built yet when the request comes.
@MainActor @Observable
final class RunOpener {
    struct Request: Equatable {
        let runID: String
        let account: SessionAccount
    }

    static let shared = RunOpener()

    private(set) var request: Request?

    func open(_ runID: String, for account: SessionAccount) {
        request = Request(runID: runID, account: account)
    }

    /// Returns the run one time. A request of an earlier sign-in is forgotten.
    func take(for account: SessionAccount) -> String? {
        guard let request else { return nil }
        self.request = nil
        return request.account == account ? request.runID : nil
    }
}
