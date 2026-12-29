import SkynetCore

/// Where the new chat works.
enum ComputerNewChatTarget: Hashable, Sendable {
    case folder(String)
    /// Nothing until the person chooses a branch, when the repository has no default.
    case repository(String, branch: String?)

    /// The name of this place in the stored choices. It has no branch, because a branch is a name.
    var memoryKey: String {
        switch self {
        case .folder(let id): "folder:" + id
        case .repository(let id, _): "repository:" + id
        }
    }
}

/// How the new chat runs. It has only ids and words of the protocol, and no name or path.
struct ComputerNewChatSettings: Equatable, Sendable {
    var model: String?
    /// Nothing when the payer has no accounts, or when the person must choose one.
    var accountID: String?
    /// Nothing for the default of the model.
    var effort: String?
    var isFast = false
    var isPlanning = false
    var mode: ComputerChatMode?
}

/// One choice of the sheet.
enum ComputerNewChatPart: String, CaseIterable, Sendable {
    case folder, branch, model, account, effort, fast, plan, mode
}

extension ComputerNewChatReport {
    /// Fits the wanted choices to what the computer has now. A choice that is gone becomes the
    /// default, and its name comes back.
    func settle(
        _ wanted: ComputerNewChatSettings?
    ) -> (settings: ComputerNewChatSettings, gone: Set<ComputerNewChatPart>) {
        var wanted = wanted ?? ComputerNewChatSettings()
        // The default of a list that is not complete can have another payer, so only the person chooses then.
        if wanted.model == nil, !hasAllModels { return (wanted, []) }
        var gone: Set<ComputerNewChatPart> = []
        var model = usableModel(wanted.model)
        if model == nil {
            if wanted.model != nil { gone.insert(.model) }
            model = usableModel(defaultModel)
            // These belong to the model before.
            wanted.accountID = nil
            wanted.effort = nil
            wanted.isFast = false
        }
        var settings = ComputerNewChatSettings(model: model?.id)

        let accounts = accounts(of: model).filter { $0.pause == nil }
        if let account = accounts.first(where: { $0.id == wanted.accountID }) {
            settings.accountID = account.id
        } else {
            if wanted.accountID != nil { gone.insert(.account) }
            // Another account is another payer, so the phone does not choose it.
            settings.accountID = accounts.first(where: \.isDefault)?.id
        }

        if let effort = wanted.effort {
            if model?.efforts.contains(effort) == true { settings.effort = effort } else { gone.insert(.effort) }
        }
        if wanted.isFast {
            if model?.hasFastAnswers == true { settings.isFast = true } else { gone.insert(.fast) }
        }
        if wanted.isPlanning {
            if model?.hasPlanMode == true { settings.isPlanning = true } else { gone.insert(.plan) }
        }

        let modes = openModes(of: model)
        if let mode = wanted.mode, modes.contains(mode) {
            settings.mode = mode
        } else {
            if wanted.mode != nil { gone.insert(.mode) }
            // Never wider than the default of the computer.
            settings.mode = modes.last { $0 <= defaultMode }
        }
        return (settings, gone)
    }

    /// No list says yet that these choices are there. The phone keeps them then, because a default can have
    /// another payer.
    func isUnsure(of settings: ComputerNewChatSettings) -> Bool {
        !hasAllModels && !settle(settings).gone.isDisjoint(with: [.model, .account, .effort, .fast, .plan])
    }

    private func usableModel(_ id: String?) -> Model? {
        guard let model = model(id), block(of: model) == nil else { return nil }
        return model
    }

    /// The same place in this report. Nothing when it is gone.
    func settle(_ target: ComputerNewChatTarget) -> (target: ComputerNewChatTarget?, gone: ComputerNewChatPart?) {
        switch target {
        case .folder(let id):
            return folders.contains { $0.id == id } ? (target, nil) : (nil, .folder)
        case .repository(let id, let branch):
            guard let repository = repositories.first(where: { $0.id == id }) else { return (nil, .folder) }
            if let branch, repository.branches.contains(branch) { return (target, nil) }
            let fallback = repository.defaultBranch.flatMap { repository.branches.contains($0) ? $0 : nil }
            return (.repository(id, branch: fallback), branch == nil ? nil : .branch)
        }
    }
}
