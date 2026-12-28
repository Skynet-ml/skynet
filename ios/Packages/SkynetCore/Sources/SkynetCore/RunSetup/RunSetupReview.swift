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
    /// `nil` for a run that needs no example data.
    public let inputs: RunSetupInputs?
    public let engine: String?
    public let models: [RunSetupModel]
    public let missing: [RunSetupField]
    /// The parts of this setup that only the web app can finish.
    public let desktopParts: [RunSetupDesktopPart]
    let savedSecretIDs: [String]
    /// The server cannot read the repository.
    public let repositoryProblem: RunSetupProblem?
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
    /// The payments that work for this model now.
    public let choices: [RunSetupPayment]

    /// The person can choose this model on the phone.
    public var isMain: Bool { role == RunSetupContract.mainRole }
}

/// Who pays for one model.
public enum RunSetupPayment: Sendable, Hashable, Codable {
    case credit
    case key(provider: String)

    /// The brand name of the key's provider, when a key pays.
    public var keyName: String? {
        if case .key(let provider) = self { KeyProvider.name(of: provider) } else { nil }
    }

    var fields: [String: Any] {
        switch self {
        case .credit: ["token_source": "managed"]
        case .key(let provider): ["token_source": "byok", "byok_provider": provider]
        }
    }
}

/// One of the person's keys as a payment for one model.
public struct RunSetupKeyChoice: Sendable, Equatable, Identifiable {
    public let key: ProviderKey
    public let payment: RunSetupPayment
    /// The server says that this key can pay for this model.
    public let canPay: Bool

    public var id: String { key.id }

    /// The server uses only the first key of a provider that is on, so only that one is a choice.
    public static func all(keys: [ProviderKey], for model: RunSetupModel) -> [RunSetupKeyChoice] {
        ProviderKeyGroup.groups(keys: keys, models: []).map { group in
            let payment = RunSetupPayment.key(provider: group.key.provider)
            return RunSetupKeyChoice(
                key: group.key, payment: payment, canPay: group.key.state == .works && model.choices.contains(payment))
        }
    }
}

/// A part that the setup still needs. The server uses the setup agent's field names.
public enum RunSetupField: Sendable, Hashable {
    case goal, repository, paths, localFolder, inputs, engine, model, metric, limit
    case other(String)

    init(_ name: String) {
        self =
            switch name {
            case "task_objective", "task_background": .goal
            case "repository", "commit", "repo_branch": .repository
            case "editable_paths": .paths
            case "repo_path": .localFolder
            case "dataset", "data_mode", "input_fields", "expected_field", "column_roles", "split", "split_fractions",
                "shuffle", "staged_dataset_id":
                .inputs
            case "engine", "optimizer_choice": .engine
            case "reflection_model_config", "model_config": .model
            case "metric_code": .metric
            case "max_cost_cents": .limit
            default: .other(name)
            }
    }
}

/// A part that stays on the computer. The setup is saved for the web app.
public enum RunSetupDesktopPart: Sendable, Hashable {
    case metricCode, inputs, localFolder, localCLI, shinkaEvolve, engineSettings
    case newSecret(name: String?)
    /// The secret is saved, but not for the host that needs it.
    case secretHost(name: String)
    case other(String)

    /// - Parameter name: A name of the server's `unsupported` list: a part, or a field that the server does not know.
    init(_ name: String) {
        self =
            switch name {
            case "local_folder", "deleted_files", "deleted": .localFolder
            case "subscription_cli": .localCLI
            case "typed_secrets", "repository_secrets": .newSecret(name: nil)
            // Each engine but this one starts from the phone.
            case "engine": .shinkaEvolve
            case "cases", "inputFields": .inputs
            case "metricModel": .metricCode
            case let name where name.hasPrefix("inputs."): .inputs
            case let name where name.hasPrefix("workspace.metric"): .metricCode
            case let name where name.hasPrefix("optimizer."): .engineSettings
            default: .other(name)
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
    /// Skynet credit has no price for this model, or the server says that the balance is empty.
    case creditFails(role: String)
    case repository(RunSetupProblem)
    case limitMissing
    case limitAboveBalance
    case balanceEmpty
}

/// What went wrong with a call. The view maps each case to its own text.
public enum RunSetupProblem: Sendable, Hashable {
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
            case "connectors.not_found": .notFound
            case "wizard.setup_draft.locked": .openOnAnotherDevice
            case RunSetupContract.incomplete: .fieldMissing
            case RunSetupContract.unsupported: .onComputer
            case "submission.validation_failed": .checkFailed
            case "quota.reached", "quota.concurrent_reached": .tooManyRuns
            case "user.storage.quota_exceeded", "wizard.setup_draft.too_large": .storageFull
            case let code? where RunSetupContract.changed.contains(code): .setupChanged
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
