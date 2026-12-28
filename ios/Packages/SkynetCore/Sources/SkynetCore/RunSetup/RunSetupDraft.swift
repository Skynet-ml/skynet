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

    /// The setup in the form of a save.
    func toSave() throws(RunSetupFailure) -> [String: Any] {
        var (draft, session) = (draft, session)
        session["state"] = state
        guard var values = draft["values"] as? [String: Any],
            let data = try? JSONSerialization.data(withJSONObject: session)
        else { throw .unreadable }
        values[Self.key] = String(decoding: data, as: UTF8.self)
        draft["values"] = values
        return draft
    }

    /// What the agent reads of the setup at the start of a turn, with the names and the rules of the web form.
    var agentFields: [String: ChatJSON] {
        var fields: [String: ChatJSON] = [:]
        func add(_ name: String, _ text: Any?) {
            if let text = text as? String, !text.isEmpty { fields[name] = .string(text) }
        }
        func add(_ name: String, list: Any?) {
            if let list = list as? [String], !list.isEmpty { fields[name] = .array(list.map(ChatJSON.string)) }
        }
        func trimmed(_ value: Any?) -> String? { (value as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) }

        func part(_ name: String) -> [String: Any] { state[name] as? [String: Any] ?? [:] }
        let (meta, task, inputs, workspace) = (part("meta"), part("task"), part("inputs"), part("workspace"))
        let files = workspace["files"] as? [String: Any] ?? [:]
        let deleted = workspace["deleted"] as? [String] ?? []
        add("job_name", meta["name"])
        add("job_description", meta["description"])
        fields["is_private"] = (meta["isPrivate"] as? Bool).map(ChatJSON.bool)
        add("task_objective", task["objective"])
        add("task_background", task["background"])
        add("optimizer_choice", part("optimizer")["choice"])

        let repo = task["repo"] as? [String: Any] ?? [:]
        if let folder = repo["localPath"] {
            fields["repo_provider"] = .string("local")
            add("repo_path", trimmed(folder))
            let choices = repo["envChoices"] as? [String: String] ?? [:]
            add("env_secret_clashes", list: (repo["envClashes"] as? [String] ?? []).filter { choices[$0] == nil })
        } else {
            fields["repo_provider"] = .string(repo["provider"] as? String ?? "github")
            add("repository", trimmed(repo["repository"]))
            let commit = trimmed(repo["commit"]) ?? ""
            add("repo_branch", commit.isEmpty ? trimmed(repo["branch"]) : commit)
        }

        add("data_mode", inputs["mode"])
        add("staged_dataset_id", inputs["stagedDatasetId"])
        add("source_dataset_id", inputs["sourceDatasetId"])
        add("dataset_columns", list: inputs["columns"])
        add("input_fields", list: inputs["inputFields"])
        add("expected_field", inputs["expectedField"])
        let cases = (inputs["cases"] as? [Any])?.count ?? 0
        if cases > 0 { fields["dataset_ready"] = .bool(true) }
        let isStored = fields["staged_dataset_id"] != nil || fields["source_dataset_id"] != nil
        let rows = cases > 0 ? cases : isStored ? inputs["rowCount"] as? Int ?? 0 : 0
        if rows > 0, fields["data_mode"] == .string("pairs") { fields["dataset_case_count"] = .integer(Int64(rows)) }

        add("run_code", workspace["runCode"])
        add("metric_code", workspace["metricCode"])
        add("ascent_toml", files["ascent.toml"])
        let others = files.filter { $0.key != "ascent.toml" }.compactMapValues { ($0 as? String).map(ChatJSON.string) }
        if !others.isEmpty { fields["workspace_files"] = .object(others) }
        add("workspace_deleted", list: deleted)
        if !files.isEmpty || !deleted.isEmpty { add("workspace_base", workspace["filesBase"]) }
        return fields
    }

    /// The same for a chat with no setup yet.
    static let newAgentFields: [String: ChatJSON] = [
        "repo_provider": .string("github"), "data_mode": .string("single"), "optimizer_choice": .string("auto"),
    ]
}

/// A choice of the person. The submit route takes no repository, engine or model, so the choice goes into the
/// stored setup, and the server reviews it again. The server puts back what it hides from a phone.
enum RunSetupDraftEdit: Sendable, Equatable {
    case engine(String)
    case model(name: String, payment: RunSetupPayment)
    /// For a setup with no repository only.
    case repository(RunSetupPick)

    func apply(to draft: [String: Any]) throws(RunSetupFailure) -> [String: Any] {
        var session = try RunSetupSession(draft)
        guard var optimizer = session.state["optimizer"] as? [String: Any],
            var task = session.state["task"] as? [String: Any], var repo = task["repo"] as? [String: Any]
        else { throw .unreadable }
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
        case .repository(let pick):
            // A typed secret belongs to its repository, so the server drops its value when the repository changes.
            guard repo["localPath"] == nil, (repo["secrets"] as? [Any] ?? []).isEmpty else {
                throw .refused(status: 422, code: RunSetupContract.unsupported)
            }
            repo.merge(["repository": pick.repository, "branch": pick.branch, "commit": ""]) { $1 }
            task["repo"] = repo
            session.state["task"] = task
        }
        session.state["optimizer"] = optimizer
        return try session.toSave()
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
