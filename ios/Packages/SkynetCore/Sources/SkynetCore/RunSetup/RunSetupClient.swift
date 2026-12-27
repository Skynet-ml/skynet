import Foundation

/// Every request of the run setup, so that this file is the list of routes that a phone needs.
/// It is an actor so that a large answer decodes away from the main thread.
actor RunSetupClient {
    private let connection: any RunSetupConnection

    init(connection: any RunSetupConnection) {
        self.connection = connection
    }

    // MARK: GitHub

    func gitHubLink() async throws -> GitHubLink {
        try GitHubLink(await json(RunSetupRequest(.get, ["connectors"])))
    }

    func gitHubSignInURL(_ callback: GitHubCallback) async throws -> URL {
        // The server refuses any other field: it alone decides where the sign-in returns.
        let answer = try await json(
            RunSetupRequest(
                .post, ["connectors", "github", "oauth", "start"], body: ["client": callback.client]))
        guard let url = answer["authorize_url"].text.flatMap(URL.init(string:)), url.scheme == "https" else {
            throw RunSetupFailure.unreadable
        }
        return url
    }

    func finishGitHub(state: String, code: String) async throws -> GitHubLink {
        try GitHubLink(
            await json(
                RunSetupRequest(
                    .post, ["connectors", "github", "oauth", "finish"], body: ["state": state, "code": code])))
    }

    func disconnectGitHub() async throws -> GitHubLink {
        try GitHubLink(await json(RunSetupRequest(.delete, ["connectors", "github"])))
    }

    func repositories(search: String) async throws -> [RunSetupRepository] {
        let answer = try await json(
            RunSetupRequest(
                .get, ["connectors", "github", "repos"], query: [("search", search.isEmpty ? nil : search)]))
        guard let rows = answer["repositories"].array else { throw RunSetupFailure.unreadable }
        return rows.compactMap { RunSetupRepository($0) }
    }

    func branches(_ repository: String) async throws -> RunSetupBranches {
        try RunSetupBranches(
            await json(RunSetupRequest(.get, ["connectors", "github", "branches"], query: [("repo", repository)])))
    }

    /// The person's own runs that a worker has or that can continue.
    func openRuns(me: String) async throws -> [RunSetupOpenRun] {
        var runs: [RunSetupOpenRun] = []
        var seen: Set<String> = []
        for status in ["pending", "validating", "running", "paused"] {
            var offset = 0
            while true {
                let page = try await json(
                    RunSetupRequest(
                        .get, ["optimizations"],
                        query: [("status", status), ("username", me), ("limit", "50"), ("offset", "\(offset)")]))
                guard let items = page["items"].array else { throw RunSetupFailure.unreadable }
                for item in items {
                    guard let id = item["optimization_id"].text, item["role"].string == nil else { continue }
                    if seen.insert(id).inserted { runs.append(RunSetupOpenRun(id: id, name: item["name"].text)) }
                }
                offset += items.count
                if items.isEmpty || offset >= page["total"].int ?? 0 { break }
            }
        }
        return runs
    }

    // MARK: Setup

    func lease(_ conversationID: String, writer: String) async throws -> RunSetupLease {
        // No `take_over`: another device keeps its setup until its lease ends.
        try RunSetupLease(
            await json(
                RunSetupRequest(
                    .post, ["wizard", "setup-draft", "lock"],
                    body: ["conversation_id": conversationID, "writer": writer])))
    }

    func review(_ conversationID: String) async throws -> RunSetupReview {
        try RunSetupContract.review(
            await json(
                RunSetupRequest(
                    .get, ["wizard", "setup-draft", "review"], query: [("conversation_id", conversationID)])))
    }

    /// Reads the stored setup, changes it, and saves it only on the revision that the person saw.
    /// The answer is false when the setup changed in between.
    func edit(
        _ edit: RunSetupDraftEdit, in conversationID: String, revision: Int, writer: String
    ) async throws -> Bool {
        let slot = try await draft(conversationID)
        guard slot.revision == revision, let draft = slot.draft else { return false }
        return try await save(
            Self.save(edit.apply(to: draft), in: conversationID, revision: revision, writer: writer)).changed
    }

    /// What the agent reads of the setup now; `nil` when the chat has none any more, because its run started.
    func agentFields(
        _ conversationID: String, account: String, pick: RunSetupPick?
    ) async throws -> [String: ChatJSON]? {
        let slot = try await draft(conversationID)
        if let draft = slot.draft { return try RunSetupSession(draft).agentFields }
        return slot.revision == 0 ? RunSetupSession(newFor: account, pick: pick).agentFields : nil
    }

    /// Reads the stored setup and decides what the agent's changes make of it. Nothing is saved yet.
    func plan(
        _ patches: [RunSetupPatch], after record: RunSetupPatchRecord?, in conversationID: String,
        account: String, pick: RunSetupPick?, writer: String, now: Date
    ) async throws -> RunSetupPatchPlan {
        let slot = try await draft(conversationID)
        guard slot.draft != nil || slot.revision == 0 else { return RunSetupPatchPlan(endedAt: slot.revision) }
        var session = RunSetupSession(newFor: account, pick: pick)
        if let draft = slot.draft { session = try RunSetupSession(draft) }
        var plan = RunSetupPatchPlan(
            patches, after: record, state: &session.state, revision: slot.revision,
            changedAt: slot.draft == nil ? nil : session.changedAt)
        if plan.after != plan.before {
            plan.save = try Self.save(
                session.draft(changedAt: now), in: conversationID, revision: slot.revision, writer: writer)
        }
        return plan
    }

    /// Sends a save. The answer says `changed: false` when the setup changed in between.
    func save(_ request: RunSetupRequest) async throws -> (revision: Int, changed: Bool) {
        let slot = try RunSetupDraftSlot(await json(request))
        return (slot.revision, slot.changed)
    }

    private func draft(_ conversationID: String) async throws -> RunSetupDraftSlot {
        try RunSetupDraftSlot(
            await json(
                RunSetupRequest(.get, ["wizard", "setup-draft"], query: [("conversation_id", conversationID)])))
    }

    private static func save(
        _ draft: [String: Any], in conversationID: String, revision: Int, writer: String
    ) throws(RunSetupFailure) -> RunSetupRequest {
        try RunSetupRequest(
            .put, ["wizard", "setup-draft"],
            query: [("conversation_id", conversationID), ("base_revision", "\(revision)"), ("writer", writer)],
            body: draft)
    }

    func options() async throws -> RunSetupOptions {
        async let engines = answer(RunSetupRequest(.get, ["blackbox", "engines"]))
        async let models = answer(RunSetupRequest(.get, ["models"]))
        async let keyModels = answer(RunSetupRequest(.get, ["billing", "byok", "models"]))
        // A server that refuses the key route to a phone must not hide the other options.
        let keyAnswer = try? await keyModels
        return try await RunSetupOptions(
            engines: SetupJSON(data: engines), creditModels: SetupJSON(data: models),
            keyModels: (try? keyAnswer.map { try SetupJSON(data: $0) }) ?? SetupJSON(nil))
    }

    /// The balance only. The rest of the answer holds prices, which the app must not show.
    func balanceCents() async throws -> Int? {
        try await json(RunSetupRequest(.get, ["billing", "wallet"]))["balance_cents"].int
    }

    func submit(_ start: RunSetupPendingStart) async throws -> String {
        try RunSetupContract.runID(await json(RunSetupContract.submit(start)))
    }

    // MARK: Restart and copy

    func restart(_ runID: String) async throws {
        _ = try await answer(RunSetupRequest(.post, ["optimizations", runID, "restart"]))
    }

    func chatID(ofRun runID: String) async throws -> String {
        guard let id = try await json(RunSetupRequest(.get, ["optimizations", runID, "chat"]))["id"].text else {
            throw RunSetupFailure.unreadable
        }
        return id
    }

    /// `nil` when the copy is in the chat. The route answers `200` also when it refuses.
    func copy(_ runID: String, into conversationID: String, replace: Bool) async throws -> String? {
        let result = try await json(
            RunSetupRequest(
                .post, ["agent", "optimization", "start"],
                body: ["conversation_id": conversationID, "clone_from": runID, "replace": replace]))
        switch result["status"].string {
        case "queued": return nil
        case "error": return result["code"].string ?? ""
        default: throw RunSetupFailure.unreadable
        }
    }

    private func json(_ request: RunSetupRequest) async throws -> SetupJSON {
        try SetupJSON(data: try await answer(request))
    }

    private func answer(_ request: RunSetupRequest) async throws -> Data {
        let response = try await connection.send(request)
        guard (200..<300).contains(response.status) else {
            throw RunSetupFailure(status: response.status, body: response.body)
        }
        return response.body
    }
}
