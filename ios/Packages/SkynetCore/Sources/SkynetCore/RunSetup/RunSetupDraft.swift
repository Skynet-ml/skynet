import Foundation

/// Who can edit a setup now.
public enum RunSetupLease: Sendable, Equatable {
    /// Not known: the first answer is open, or the connection is lost.
    case unknown
    case held
    case otherDevice
    case agent

    init(_ json: SetupJSON) throws(RunSetupFailure) {
        guard let held = json["held"].bool else { throw .unreadable }
        self = held ? .held : json["agent"].bool == true ? .agent : .otherDevice
    }
}

/// The stored web setup, as `GET /wizard/setup-draft` gives it.
struct RunSetupDraftSlot {
    let revision: Int
    let changed: Bool
    /// `nil` when the chat has no setup, or when its run started.
    let draft: [String: Any]?

    init(_ json: SetupJSON) throws(RunSetupFailure) {
        guard let revision = json["revision"].int else { throw .unreadable }
        self.revision = revision
        changed = json["changed"].bool ?? false
        draft = json["draft"].object
    }
}

/// The web wizard's state inside a stored setup. All that nobody changes here stays as it is.
struct RunSetupSession {
    private static let key = "skynet.wizard.session.v1"

    private var draft: [String: Any]
    private var session: [String: Any]
    var state: [String: Any]

    init(_ draft: [String: Any]) throws(RunSetupFailure) {
        guard let text = (draft["values"] as? [String: Any])?[Self.key] as? String,
            let session = try SetupJSON(data: Data(text.utf8)).object,
            let state = session["state"] as? [String: Any]
        else { throw .unreadable }
        self.draft = draft
        self.session = session
        self.state = state
    }

    /// The first setup of a chat.
    init(newFor account: String, pick: RunSetupPick? = nil) {
        draft = ["values": [String: Any](), "chat": NSNull(), "staged_dataset_id": NSNull()]
        // The web app opens only a setup with this form of the account.
        session = ["account": account.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()]
        var setup = RunSetupState(RunSetupState.new)
        if let pick {
            setup.apply(
                RunSetupPatch(
                    id: "", turnBegan: nil,
                    fields: ["repository": .string(pick.repository), "repo_branch": .string(pick.branch)]))
        }
        state = setup.json
    }

    var agentFields: [String: ChatJSON] { RunSetupState(state).agentFields }

    /// When a device last changed the setup, by its own clock.
    var changedAt: Date? {
        (draft["left_at"] as? Int).map { Date(timeIntervalSince1970: Double($0) / 1000) }
    }

    /// The setup in the form of a save. It throws for a setup with a typed secret: the phone gets no value of it,
    /// so a save would erase the value.
    func draft(changedAt: Date? = nil) throws(RunSetupFailure) -> [String: Any] {
        let repo = (state["task"] as? [String: Any])?["repo"] as? [String: Any]
        guard (repo?["secrets"] as? [Any] ?? []).isEmpty else {
            throw .refused(status: 422, code: RunSetupContract.unsupported)
        }
        var (draft, session) = (draft, session)
        session["state"] = state
        guard var values = draft["values"] as? [String: Any],
            let data = try? JSONSerialization.data(withJSONObject: session)
        else { throw .unreadable }
        values[Self.key] = String(decoding: data, as: UTF8.self)
        draft["values"] = values
        if let changedAt { draft["left_at"] = Int(changedAt.timeIntervalSince1970 * 1000) }
        return draft
    }
}

/// A change that the person makes on the review. The submit route takes no engine and no model, so
/// the change goes into the stored setup, and the server reviews it again.
enum RunSetupDraftEdit: Sendable, Equatable {
    case engine(String)
    case model(name: String, payment: RunSetupPayment)

    func apply(to draft: [String: Any]) throws(RunSetupFailure) -> [String: Any] {
        var session = try RunSetupSession(draft)
        guard var optimizer = session.state["optimizer"] as? [String: Any] else { throw .unreadable }
        switch self {
        case .engine(let id):
            optimizer["choice"] = id
        case .model(let name, let payment):
            // Limits and effort of the old model can be wrong for the new one, so they do not stay.
            var model: [String: Any] = ["name": name]
            model.merge(payment.fields) { $1 }
            optimizer["reflectionModel"] = model
            var follows = optimizer["followsDefaults"] as? [String: Any] ?? [:]
            follows["reflectionModel"] = false
            optimizer["followsDefaults"] = follows
        }
        session.state["optimizer"] = optimizer
        return try session.draft()
    }
}

public struct RunSetupEngine: Sendable, Equatable, Identifiable {
    public static let autoID = "auto"
    static let shinkaID = "shinka_evolve"

    public let id: String
    /// `nil` for Auto, whose name is a string of the app.
    public let label: String?
    public let isAvailable: Bool
}

/// A model with the one who pays for it.
public struct RunSetupModelChoice: Sendable, Hashable {
    public let name: String
    public let label: String
    public let payment: RunSetupPayment
}

/// What the person can pick on the review.
public struct RunSetupOptions: Sendable, Equatable {
    public let engines: [RunSetupEngine]
    public let creditModels: [RunSetupModelChoice]
    public let keyModels: [RunSetupModelChoice]

    init(engines: SetupJSON, creditModels: SetupJSON, keyModels: SetupJSON) throws(RunSetupFailure) {
        guard let list = engines["engines"].array, let credit = creditModels["models"].array else {
            throw .unreadable
        }
        self.engines =
            [
                RunSetupEngine(
                    id: RunSetupEngine.autoID, label: nil, isAvailable: engines["auto_available"].bool ?? false)
            ]
            + list.compactMap { engine in
                guard let id = engine["id"].text, id != RunSetupEngine.shinkaID else { return nil }
                return RunSetupEngine(
                    id: id, label: engine["label"].text ?? id, isAvailable: engine["available"].bool ?? false)
            }
        self.creditModels = credit.compactMap { model in
            guard let name = model["value"].text, model["available"].bool == true else { return nil }
            return RunSetupModelChoice(name: name, label: model["label"].text ?? name, payment: .credit)
        }
        self.keyModels = (keyModels["models"].array ?? []).compactMap { model in
            // `provider` is the model's name prefix, not the name of the key's connection.
            guard let name = model["value"].text, let provider = model["byok_provider"].text else { return nil }
            return RunSetupModelChoice(
                name: name, label: model["label"].text ?? name, payment: .key(provider: provider))
        }
    }
}
