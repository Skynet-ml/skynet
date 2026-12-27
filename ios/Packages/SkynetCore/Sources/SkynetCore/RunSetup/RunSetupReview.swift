import Foundation

/// What the server says about a setup before it starts. The server is the only one that knows it:
/// the phone does not read the web wizard's state to show it.
public struct RunSetupReview: Sendable, Equatable {
    let revision: Int
    public let goal: String?
    public let repository: String?
    public let branch: String?
    public let editablePaths: [String]
    /// Read-only code or command.
    public let metric: String?
    public let inputs: RunSetupInputs
    public let engine: String?
    public let models: [RunSetupModel]
    public let missing: [RunSetupField]
    /// The parts of this setup that only the web app can finish.
    public let desktopParts: [RunSetupDesktopPart]
    public let secrets: [RunSetupSecret]
    let limitCents: Int?
}

public struct RunSetupInputs: Sendable, Equatable {
    public let rowCount: Int?
    public let label: String?
    public let fields: [String]
}

public struct RunSetupModel: Sendable, Equatable {
    public let role: String
    public let name: String
    /// The source in the setup. `nil` when the setup names none that the phone knows.
    let payment: RunSetupPayment?
    public let choices: [RunSetupPaymentChoice]

    /// The person can choose this model on the phone.
    public var isMain: Bool { role == RunSetupContract.mainRole }
}

public struct RunSetupSecret: Sendable, Equatable {
    public let name: String
    let id: String?
}

/// Who pays for one model.
public enum RunSetupPayment: Sendable, Hashable, Codable {
    case credit
    case key(provider: String)

    var fields: [String: Any] {
        switch self {
        case .credit: ["token_source": "managed"]
        case .key(let provider): ["token_source": "byok", "byok_provider": provider]
        }
    }
}

public struct RunSetupPaymentChoice: Sendable, Equatable {
    public let payment: RunSetupPayment
    /// The person's own name for the key.
    public let label: String?
    public let last4: String?
    public let works: Bool
}

/// A part that the setup still needs. The server uses the setup agent's field names.
public enum RunSetupField: Sendable, Hashable {
    case goal, repository, localFolder, inputs, model, metric
    case other(String)

    init(_ name: String) {
        self =
            switch name {
            case "task_objective": .goal
            case "repository": .repository
            case "repo_path": .localFolder
            case "dataset": .inputs
            case "reflection_model_config": .model
            case "metric_code": .metric
            default: .other(name)
            }
    }
}

/// A part that stays on the computer. The setup is saved for the web app.
public enum RunSetupDesktopPart: Sendable, Hashable {
    case metricCode, metricHardening, datasetUpload, columnMapping, localFolder, localCLI, shinkaEvolve
    case engineSettings
    case newSecret(name: String?)
    case other(String)

    init(_ code: String, name: String? = nil) {
        self =
            switch code {
            case "metric_code": .metricCode
            case "metric_hardening": .metricHardening
            case "dataset_upload": .datasetUpload
            case "column_mapping": .columnMapping
            case "local_folder": .localFolder
            case "local_cli": .localCLI
            case "shinka_evolve": .shinkaEvolve
            case "engine_settings": .engineSettings
            case "new_secret": .newSecret(name: name)
            default: .other(code)
            }
    }
}

/// Why a setup cannot start as it is. No case holds an amount or a way to pay.
public enum RunSetupBlocker: Sendable, Hashable {
    case missing(RunSetupField)
    case onComputer(RunSetupDesktopPart)
    case choosePayment(role: String)
    /// The chosen key does not work or is gone. The choice stays until the person changes it.
    case keyFails(role: String, provider: String)
    case limitMissing
    case limitAboveBalance
    case balanceEmpty
}

/// What went wrong with a call. The view maps each case to its own text.
public enum RunSetupProblem: Sendable, Equatable {
    case noConnection
    case gitHubNeeded
    case consentNeeded
    case balanceEmpty
    case limitTooLow
    /// The balance or the limit: the server does not say which one.
    case notCovered
    case keyFailed
    case setupChanged
    case openOnAnotherDevice
    case fieldMissing
    case onComputer
    /// The server could not check the repository or the metric.
    case checkFailed
    case tooManyRuns
    case storageFull
    case notFound
    case other(status: Int?)

    public init(_ failure: RunSetupFailure) {
        guard case .refused(let status, let code) = failure else {
            self = failure == .unreachable ? .noConnection : .other(status: nil)
            return
        }
        self =
            switch code {
            case "connectors.not_connected", "connectors.expired", "connectors.reconnect_required": .gitHubNeeded
            case RunSetupContract.consent: .consentNeeded
            case "wizard.setup_draft.locked": .openOnAnotherDevice
            case RunSetupContract.incomplete: .fieldMissing
            case RunSetupContract.unsupported: .onComputer
            case "submission.validation_failed": .checkFailed
            case "quota.reached", "quota.concurrent_reached": .tooManyRuns
            case "user.storage.quota_exceeded", "wizard.setup_draft.too_large": .storageFull
            case let code? where RunSetupContract.changedRevision.contains(code): .setupChanged
            case let code? where code.hasPrefix("billing.byok_") || code.hasPrefix("submission.byok_"): .keyFailed
            default:
                switch MoneyNotice(code: code, status: status) {
                case .balanceTooLow: .balanceEmpty
                case .limitReached, .limitTooLow: .limitTooLow
                case .notCovered: .notCovered
                case nil: status == 404 ? .notFound : .other(status: status)
                }
            }
    }
}

/// One submission that the server may already have. The app keeps it on disk until it is `nil` again,
/// so that an app that ends in between sends the same request and not a second run.
public struct RunSetupPendingStart: Sendable, Equatable, Codable {
    public struct ModelPayment: Sendable, Equatable, Codable {
        public let role: String
        public let name: String
        public let payment: RunSetupPayment
    }

    public let key: String
    public let conversationID: String
    let writer: String
    let revision: Int
    public let limitCents: Int
    public let payments: [ModelPayment]
    let secretIDs: [String]
}
