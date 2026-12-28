import Foundation
import SkynetCore

/// What a computer can run, and where. All ids come from the computer.
struct ComputerNewChatReport: Equatable, Sendable {
    /// The computer reads only what it knows already, so it can be unsure.
    enum Check: Sendable { case yes, no, unknown }

    /// A coding CLI on the computer. It uses its own plan.
    struct CLI: Identifiable, Equatable, Sendable {
        let id: String
        let name: String
        var isInstalled = true
        var isEnabled = true
        var isSignedIn = Check.yes
    }

    enum Pause: Equatable, Sendable {
        /// The person paused it on the computer.
        case byPerson
        /// The plan has nothing left until this time.
        case limitReached(until: Date?)
        case unknown
    }

    struct Account: Identifiable, Equatable, Sendable {
        let id: String
        let cliID: String
        let name: String
        var isDefault = false
        var pause: Pause?
    }

    /// A key that the person saved. The key itself never comes to the phone.
    struct Key: Identifiable, Equatable, Sendable {
        let id: String
        let label: String
        let lastCharacters: String
        var works = Check.yes
    }

    enum Payer: Hashable, Sendable {
        case cli(String)
        case credit
        case key(String)
    }

    struct Model: Identifiable, Equatable, Sendable {
        /// The value that the start sends.
        let id: String
        let name: String
        let payer: Payer
        var efforts: [String] = []
        var hasFastAnswers = false
        var hasPlanMode = false
        var modes = ComputerChatMode.allCases
    }

    struct Folder: Identifiable, Equatable, Sendable {
        let id: String
        let name: String
    }

    /// A repository that the computer can clone.
    struct Repository: Identifiable, Equatable, Sendable {
        let id: String
        let name: String
        var branches: [String]
        var defaultBranch: String?
    }

    var clis: [CLI] = []
    var accounts: [Account] = []
    var keys: [Key] = []
    var models: [Model] = []
    var folders: [Folder] = []
    var repositories: [Repository] = []
    /// `fullAccess` only when its own switch is on.
    var highestMode = ComputerChatMode.supervised
    var defaultMode = ComputerChatMode.supervised
    /// Nothing when the computer has no default. The person then chooses, because each model has its payer.
    var defaultModel: String?
    /// No while the computer still misses a list. Only then can a model be absent and not gone.
    var hasAllModels = true
}

/// Why a model is gray.
enum ComputerNewChatBlock: Equatable, Sendable {
    /// The CLI is off or not installed on the computer.
    case off
    case signedOut
    case paused(ComputerNewChatReport.Pause)
    case keyNotWorking
    /// The model has no mode up to the limit.
    case modeAboveLimit
}

/// The models with one payer. A CLI that cannot run now is here too, so that the screen can say why.
struct ComputerNewChatGroup: Identifiable, Equatable {
    enum ID: Hashable {
        case cli(String)
        case credit, keys
    }

    let id: ID
    /// The name of the CLI.
    var name: String?
    var block: ComputerNewChatBlock?
    /// The computer does not know if the CLI is signed in.
    var isUnsure = false
    let models: [ComputerNewChatReport.Model]
}

extension ComputerNewChatReport {
    var hasNoPlace: Bool { folders.isEmpty && repositories.isEmpty }

    var groups: [ComputerNewChatGroup] {
        var groups = clis.filter(\.isInstalled).map { cli in
            ComputerNewChatGroup(
                id: .cli(cli.id), name: cli.name, block: block(of: cli), isUnsure: cli.isSignedIn == .unknown,
                models: models.filter { $0.payer == .cli(cli.id) })
        }
        let onCredit = models.filter { $0.payer == .credit }
        if !onCredit.isEmpty { groups.append(ComputerNewChatGroup(id: .credit, models: onCredit)) }
        let onKeys = models.filter { if case .key = $0.payer { true } else { false } }
        if !onKeys.isEmpty { groups.append(ComputerNewChatGroup(id: .keys, models: onKeys)) }
        return groups
    }

    func model(_ id: String?) -> Model? { models.first { $0.id == id } }

    /// The key that pays for the model.
    func key(of model: Model) -> Key? {
        guard case .key(let id) = model.payer else { return nil }
        return keys.first { $0.id == id }
    }

    /// The accounts that can pay for the model. A model on credit or on a key has none.
    func accounts(of model: Model?) -> [Account] {
        guard case .cli(let id) = model?.payer else { return [] }
        return accounts.filter { $0.cliID == id }
    }

    func block(of model: Model) -> ComputerNewChatBlock? {
        let payerBlock: ComputerNewChatBlock? =
            switch model.payer {
            case .cli(let id): clis.first { $0.id == id }.map(block) ?? .off
            case .credit: nil
            case .key: key(of: model).map { $0.works == .no } ?? true ? .keyNotWorking : nil
            }
        return payerBlock ?? (openModes(of: model).isEmpty ? .modeAboveLimit : nil)
    }

    private func block(of cli: CLI) -> ComputerNewChatBlock? {
        if !cli.isInstalled || !cli.isEnabled { return .off }
        if cli.isSignedIn == .no { return .signedOut }
        let accounts = accounts.filter { $0.cliID == cli.id }
        guard !accounts.isEmpty, accounts.allSatisfy({ $0.pause != nil }) else { return nil }
        return (accounts.first(where: \.isDefault) ?? accounts[0]).pause.map { .paused($0) }
    }

    /// The modes of the model up to the limit.
    func openModes(of model: Model?) -> [ComputerChatMode] {
        (model?.modes ?? ComputerChatMode.allCases).filter { $0 <= highestMode }.sorted()
    }
}
