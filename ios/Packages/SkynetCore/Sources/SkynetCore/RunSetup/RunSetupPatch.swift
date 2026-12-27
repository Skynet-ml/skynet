import Foundation

/// What one tool of the setup agent changed. The server stores nothing: whoever shows the chat puts the
/// change into the stored setup. `contracts/run-setup/patch-cases.json` says how, for the web app and the phone.
struct RunSetupPatch: Sendable, Equatable {
    /// The id of the tool call, the same in a live turn and in the stored chat.
    let id: String
    /// When the person sent the message of this turn.
    let turnBegan: Date?
    let fields: [String: ChatJSON]
}

/// A part of the agent's change that a phone may not write.
public enum RunSetupUnsaved: Codable, Sendable, Hashable {
    /// The rows of a dataset that the agent made. The server gives them only to the web app.
    case dataset
    case deletedFiles
    /// A file that the agent deleted and wrote again.
    case file(String)
    case newRepository
    /// A model with its own endpoint or its own settings.
    case model
}

/// The state of the web wizard, with the agent's changes.
struct RunSetupState {
    /// A part of the setup that the agent can change. Two devices can change two parts without a conflict.
    typealias Part = String

    private(set) var json: [String: Any]
    private(set) var unsaved: [RunSetupUnsaved] = []

    init(_ json: [String: Any]) { self.json = json }

    /// The setup that a first change starts from, as in the web app.
    static var new: [String: Any] {
        [
            "step": "task", "furthestStep": "task", "level": "expert",
            "task": [
                "objective": "", "background": "",
                "repo": ["repository": "", "branch": "", "commit": "", "editablePaths": ["."], "setupCommand": ""],
            ] as [String: Any],
            "inputs": [
                "mode": "single", "cases": [Any](), "stagedDatasetId": NSNull(), "sourceDatasetId": NSNull(),
                "datasetLabel": NSNull(), "columns": [Any](), "sampleRows": [Any](), "rowCount": 0,
                "inputFields": [Any](), "expectedField": NSNull(), "split": ["train": 0.7, "val": 0.15, "test": 0.15],
                "shuffle": true, "rationale": "",
            ] as [String: Any],
            "optimizer": [
                "choice": "auto", "taskModel": NSNull(), "reflectionModel": NSNull(),
                "followsDefaults": ["taskModel": true, "reflectionModel": true], "extraReflectionModels": [Any](),
                "budget": ["max_scorer_runs": NSNull(), "max_iterations": NSNull()], "maxCostCents": NSNull(),
                "budgetUncapped": false, "proposer": ["max_candidates_per_iter": 3, "ralph": true] as [String: Any],
                "shinka": NSNull(), "sandboxProvider": NSNull(),
            ] as [String: Any],
            "workspace": [
                "runCode": "", "metricCode": "", "metricModel": NSNull(), "files": [String: Any](),
                "metricTimeoutSeconds": 60,
            ] as [String: Any],
            "meta": ["name": "", "description": "", "isPrivate": true, "tokenSource": "managed"] as [String: Any],
        ]
    }

    // MARK: Parts

    /// The parts that are one value of the setup, with their place.
    private static let places: [(part: Part, slice: String, name: String)] = [
        ("job_name", "meta", "name"), ("job_description", "meta", "description"),
        ("is_private", "meta", "isPrivate"), ("task_objective", "task", "objective"),
        ("task_background", "task", "background"), ("data_mode", "inputs", "mode"),
        ("split_fractions", "inputs", "split"), ("shuffle", "inputs", "shuffle"),
        ("optimizer_choice", "optimizer", "choice"), ("max_cost_cents", "optimizer", "maxCostCents"),
        ("model_config", "optimizer", "taskModel"), ("reflection_model_config", "optimizer", "reflectionModel"),
        ("run_code", "workspace", "runCode"), ("metric_code", "workspace", "metricCode"),
        ("workspace_base", "workspace", "filesBase"), ("workspace_deleted", "workspace", "deleted"),
    ]
    /// The name of the whole setup in `values`.
    static let whole = "setup"
    private static let filePrefix = "workspace_files/"

    static func isDraftFile(_ part: Part) -> Bool { part.hasPrefix(filePrefix) }

    /// The agent's names of files that have their own part.
    private static let fileParts = ["run.py": "run_code", "metric.py": "metric_code"]

    static func part(ofFile path: String) -> Part { fileParts[path] ?? filePrefix + path }

    /// Each part with a short name of its value.
    var values: [Part: String] {
        var values: [Part: String] = [:]
        for place in Self.places { values[place.part] = Self.digest(self[place.slice][place.name]) }
        let repo = self["task"]["repo"] as? [String: Any] ?? [:]
        values["repository"] = Self.digest(repo["repository"])
        values["repo_branch"] = Self.digest([repo["branch"], repo["commit"]].map { $0 ?? NSNull() })
        let inputs = self["inputs"]
        values["column_roles"] = Self.digest(
            [inputs["inputFields"], inputs["expectedField"]].map { $0 ?? NSNull() })
        for (path, text) in files { values[Self.part(ofFile: path)] = Self.digest(text) }
        values[Self.whole] = Self.digest(json)
        return values
    }

    /// The parts that a patch writes.
    static func parts(of patch: RunSetupPatch) -> Set<Part> {
        var parts = Set(patch.fields.keys)
        for path in patch.fields["workspace_files"]?.object?.keys ?? [:].keys { parts.insert(part(ofFile: path)) }
        parts.remove("workspace_files")
        if parts.remove("ascent_toml") != nil { parts.insert(part(ofFile: "ascent.toml")) }
        return parts
    }

    /// FNV-1a: the same in each launch of the app. It keeps whole files out of the phone's settings.
    private static func digest(_ value: Any?) -> String {
        let data = try? JSONSerialization.data(
            withJSONObject: value ?? NSNull(), options: [.sortedKeys, .fragmentsAllowed])
        var hash: UInt64 = 0xcbf2_9ce4_8422_2325
        for byte in data ?? Data() { hash = (hash ^ UInt64(byte)) &* 0x100_0000_01b3 }
        return String(hash, radix: 36)
    }

    private subscript(slice: String) -> [String: Any] {
        get { json[slice] as? [String: Any] ?? [:] }
        set { json[slice] = newValue }
    }

    private var files: [String: Any] {
        get { self["workspace"]["files"] as? [String: Any] ?? [:] }
        set { self["workspace"]["files"] = newValue }
    }

    private var deleted: [String] { self["workspace"]["deleted"] as? [String] ?? [] }

    // MARK: Agent

    /// What the agent reads of the setup at the start of a turn, with the names and the rules of the web form.
    /// `patch-cases.json` has the same fields for each of its setups.
    var agentFields: [String: ChatJSON] {
        var fields: [String: ChatJSON] = [:]
        func add(_ name: String, _ text: Any?) {
            if let text = text as? String, !text.isEmpty { fields[name] = .string(text) }
        }
        func add(_ name: String, list: Any?) {
            if let list = list as? [String], !list.isEmpty { fields[name] = .array(list.map(ChatJSON.string)) }
        }
        func trimmed(_ value: Any?) -> String? { (value as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) }

        let (meta, task, inputs, workspace) = (self["meta"], self["task"], self["inputs"], self["workspace"])
        add("job_name", meta["name"])
        add("job_description", meta["description"])
        fields["is_private"] = (meta["isPrivate"] as? Bool).map(ChatJSON.bool)
        add("task_objective", task["objective"])
        add("task_background", task["background"])
        add("optimizer_choice", self["optimizer"]["choice"])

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

    // MARK: Apply

    /// Writes the agent's change as the web app does.
    /// - Parameter kept: Parts that another device changed after the agent. Their values stay.
    mutating func apply(_ patch: RunSetupPatch, keeping kept: Set<Part> = []) {
        var fields = patch.fields.filter { !kept.contains($0.key) }
        if fields.removeValue(forKey: "staged_dataset_id")?.string?.isEmpty == false {
            // The roles and the metric of this result belong to rows that the phone does not have.
            for name in ["column_roles", "metric_code"] { fields[name] = nil }
            unsaved.append(.dataset)
        }
        for name in ["job_name", "job_description", "task_objective", "task_background", "run_code", "metric_code"] {
            if let text = fields[name]?.string { set(name, text) }
        }
        for name in ["is_private", "shuffle"] {
            if let value = fields[name]?.bool { set(name, value) }
        }
        for name in ["data_mode", "optimizer_choice", "workspace_base"] {
            if let text = fields[name]?.string, !text.isEmpty { set(name, text) }
        }
        if let split = fields["split_fractions"]?.object, let train = split["train"]?.double,
            let val = split["val"]?.double, let test = split["test"]?.double
        {
            set("split_fractions", ["train": train, "val": val, "test": test])
        }
        if let limit = fields["max_cost_cents"] {
            if limit == .null { set("max_cost_cents", NSNull()) }
            if let cents = limit.int, cents > 0 { set("max_cost_cents", cents) }
        }
        for (name, role) in [("model_config", "taskModel"), ("reflection_model_config", "reflectionModel")] {
            if let model = fields[name]?.object { setModel(model, name, role) }
        }
        setRepository(fields["repository"]?.string, branch: fields["repo_branch"]?.string)
        if fields["repo_created_by_skynet"]?.bool == true { unsaved.append(.newRepository) }
        setRoles(fields["column_roles"]?.object, columns: fields["dataset_columns"]?.array ?? [])
        setDeleted(fields["workspace_deleted"]?.array?.compactMap(\.string))
        var written = fields["workspace_files"]?.object ?? [:]
        written["ascent.toml"] = fields["ascent_toml"] ?? written["ascent.toml"]
        for path in written.keys.sorted() where !kept.contains(Self.part(ofFile: path)) {
            if let text = written[path]?.string { write(path, text) }
        }
    }

    private mutating func set(_ part: Part, _ value: Any) {
        guard let place = Self.places.first(where: { $0.part == part }) else { return }
        self[place.slice][place.name] = value
    }

    private mutating func setModel(_ model: [String: ChatJSON], _ part: Part, _ role: String) {
        guard model["name"]?.string?.isEmpty == false else { return }
        // The server refuses a key or an endpoint from a phone. Another extra setting can hold one.
        let isSafe = ["api_key", "api_base", "base_url"].allSatisfy { (model[$0] ?? .null) == .null }
            && Set((model["extra"]?.object ?? [:]).keys).isSubset(of: ["reasoning_effort"])
        guard isSafe else { return unsaved.append(.model) }
        set(part, ["token_source": "managed"].merging(model.mapValues(\.any)) { $1 })
        var follows: [String: Any] = ["taskModel": false, "reflectionModel": false]
        follows.merge(self["optimizer"]["followsDefaults"] as? [String: Any] ?? [:]) { $1 }
        follows[role] = false
        self["optimizer"]["followsDefaults"] = follows
    }

    private mutating func setRepository(_ repository: String?, branch: String?) {
        guard var repo = self["task"]["repo"] as? [String: Any], repo["localPath"] == nil else { return }
        func text(_ name: String) -> String { repo[name] as? String ?? "" }
        let names = ["repository", "branch", "commit"]
        let before = names.map { text($0).trimmingCharacters(in: .whitespacesAndNewlines) }
        if let repository, !repository.isEmpty, repository != text("repository") {
            repo.merge(["repository": repository, "branch": "", "commit": ""]) { $1 }
            if repo["createdBySkynet"] as? Bool == true { repo["createdBySkynet"] = false }
        }
        if let branch { repo.merge(["branch": branch, "commit": ""]) { $1 } }
        self["task"]["repo"] = repo
        // The draft files are whole copies of the old tree.
        guard names.map({ text($0).trimmingCharacters(in: .whitespacesAndNewlines) }) != before,
            !files.isEmpty || !deleted.isEmpty
        else { return }
        files = [:]
        self["workspace"]["filesBase"] = nil
        self["workspace"]["deleted"] = nil
    }

    private mutating func setRoles(_ roles: [String: ChatJSON]?, columns named: [ChatJSON]) {
        guard let roles else { return }
        // An object has no order here, so the list of the columns gives it.
        let names = named.compactMap(\.string).filter { roles[$0] != nil }
        let inputs = names.filter { roles[$0]?.string == "input" }
        guard !inputs.isEmpty, let output = names.first(where: { roles[$0]?.string == "output" }) else { return }
        let columns = self["inputs"]["columns"] as? [String] ?? []
        guard !columns.isEmpty else {
            self["inputs"].merge(["inputFields": inputs, "expectedField": output]) { $1 }
            return
        }
        let used = columns.filter { inputs.contains($0) && $0 != output }
        // The rows of a library dataset stay on the server.
        let hasRows = (self["inputs"]["sourceDatasetId"] as? String ?? "").isEmpty
        let rows = hasRows ? (self["inputs"]["cases"] as? [[String: Any]] ?? []).map(Self.row) : []
        func input(_ row: [String: Any]) -> [String: Any] { row.filter { used.contains($0.key) } }
        let change: [String: Any] =
            columns.contains(output)
            ? [
                "mode": "pairs", "inputFields": used, "expectedField": output,
                "cases": rows.map { ["input": input($0), "expected": $0.filter { $0.key == output }] },
            ]
            : [
                "mode": "single", "inputFields": used, "expectedField": NSNull(),
                "cases": rows.prefix(1).map { ["input": input($0)] },
            ]
        self["inputs"].merge(change) { $1 }
    }

    private static func row(_ item: [String: Any]) -> [String: Any] {
        (item["input"] as? [String: Any] ?? [:]).merging(item["expected"] as? [String: Any] ?? [:]) { $1 }
    }

    /// The server refuses a changed list from a phone, but not an empty one.
    private mutating func setDeleted(_ paths: [String]?) {
        guard let paths, paths != deleted else { return }
        if paths.isEmpty { set("workspace_deleted", paths) } else { unsaved.append(.deletedFiles) }
    }

    private mutating func write(_ path: String, _ text: String) {
        if let part = Self.fileParts[path] { return set(part, text) }
        guard files[path] as? String != text else { return }
        if deleted.contains(path) {
            // A written file leaves the list of the deleted ones.
            guard deleted.count == 1 else { return unsaved.append(.file(path)) }
            set("workspace_deleted", [String]())
        }
        files[path] = text
    }
}

extension ChatJSON {
    /// The value as `JSONSerialization` takes it.
    var any: Any {
        switch self {
        case .null: NSNull()
        case let .bool(value): value
        case let .integer(value): value
        case let .number(value): value
        case let .string(value): value
        case let .array(value): value.map(\.any)
        case let .object(value): value.mapValues(\.any)
        }
    }
}
