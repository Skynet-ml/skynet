import Foundation
import Testing

@testable import SkynetCore

/// A stand-in for the server. It keeps one setup, one lease and the runs by their key.
@MainActor
final class FakeSetupServer: RunSetupConnection {
    struct Offline: Error {}

    private(set) var requests: [RunSetupRequest] = []
    var isOnline = true
    /// A test answers a request by itself here, before the usual answer.
    var intercept: @MainActor (RunSetupRequest) async -> RunSetupResponse? = { _ in nil }
    /// The server does the work, but the answer does not arrive.
    var losesReply: @MainActor (RunSetupRequest) -> Bool = { _ in false }

    var isGitHubConnected = true
    var gitHubStatus = "connected"
    var gitHubState = "state-1"
    var repositories = ["octo/parser", "octo/site"]
    var branches = ["dev", "main"]
    var defaultBranch = "main"

    var revision = 3
    var hasSetup = true
    var repository = "octo/parser"
    /// The names of the secrets that a person typed on the web. Only the server has their values.
    var typedSecrets: [String] = []
    var engine = "auto"
    var model = "openai/gpt-mini"
    var payment: [String: Any] = ["token_source": "managed"]
    var otherModels: [[String: Any]] = []
    var missing: [String] = []
    var unsupported: [String] = []
    var repositoryError: String?
    /// Without one, the metric is `metric.py` of the repository, and the server must read it.
    var hasDraftMetric = true
    var secrets: [[String: Any]] = []
    var limit: Int? = 300
    var balance = 1000
    var keyWorks = true
    var holder: String?
    private(set) var runs: [String: String] = [:]

    nonisolated func send(_ request: RunSetupRequest) async throws -> RunSetupResponse {
        guard let response = await reply(request) else { throw Offline() }
        return response
    }

    private func reply(_ request: RunSetupRequest) async -> RunSetupResponse? {
        requests.append(request)
        guard isOnline else { return nil }
        if let response = await intercept(request) { return response }
        let response = usual(request)
        return losesReply(request) ? nil : response
    }

    private func usual(_ request: RunSetupRequest) -> RunSetupResponse {
        let path = String(request.target.prefix { $0 != "?" })
        let body = request.body.flatMap { try? SetupJSON(data: $0) } ?? SetupJSON(nil)
        switch "\(request.method.rawValue) \(path)" {
        case "GET /connectors": return .ok(connectors)
        case "POST /connectors/github/oauth/start":
            return .ok(["authorize_url": "https://github.com/login/oauth/authorize?client_id=x&state=\(gitHubState)"])
        case "POST /connectors/github/oauth/finish":
            isGitHubConnected = true
            gitHubStatus = "connected"
            return .ok(connectors)
        case "DELETE /connectors/github":
            isGitHubConnected = false
            return .ok(connectors)
        case "GET /connectors/github/repos":
            return .ok(["repositories": repositories.map { ["full_name": $0, "private": false] }])
        case "GET /connectors/github/branches":
            // The server adds the default branch to the list, also for a repository with no commit.
            let first = branches.contains(defaultBranch) ? [] : [defaultBranch]
            return .ok(["default_branch": defaultBranch, "branches": first + branches])
        case "POST /wizard/setup-draft/lock":
            let writer = body["writer"].string!
            if holder == nil { holder = writer }
            return .ok([
                "held": holder == writer, "holder": holder!, "agent": holder!.hasPrefix("agent:"),
                "expires_at": "2026-12-27T10:00:30Z",
            ])
        case "GET /wizard/setup-draft/review":
            return hasSetup ? .ok(review) : .error(404, "wizard.setup_draft.not_found")
        case "GET /wizard/setup-draft": return .ok(slot(changed: false))
        case "PUT /wizard/setup-draft":
            guard query(request, "base_revision") == "\(revision)" else { return .ok(slot(changed: false)) }
            // The phone may save beside its own turn.
            guard [query(request, "writer"), Self.phoneTurn].contains(holder) else {
                return .error(409, "wizard.setup_draft.locked")
            }
            let state = Self.wizardState(body)
            let repo = state["task"]["repo"]
            // `keep_hidden_parts`: a typed value stays only with its entry and its repository.
            let kept = (repo["secrets"].array ?? []).map { $0["name"].string! }
            typedSecrets = repo["repository"].string == repository ? typedSecrets.filter(kept.contains) : []
            repository = repo["repository"].string!
            engine = state["optimizer"]["choice"].string!
            model = state["optimizer"]["reflectionModel"]["name"].string!
            payment = state["optimizer"]["reflectionModel"].object!.filter { ["token_source", "byok_provider"].contains($0.key) }
            revision += 1
            return .ok(slot(changed: true))
        case "POST /wizard/setup-draft/submit": return submit(request, body)
        case "GET /billing/wallet":
            return .ok(["balance_cents": balance, "pricing": ["usage_markup": 1.1]])
        default: return .error(404, "unknown")
        }
    }

    static let phoneTurn = "agent:phone-turn"

    /// The server saves the fields of a phone's turn (`phone_turn.py`). A model that keeps its name keeps its payment.
    func agentWrites(model name: String? = nil, engine: String? = nil, limit: Int? = nil) {
        if let name, name != model { (model, payment) = (name, ["token_source": "managed"]) }
        self.engine = engine ?? self.engine
        self.limit = limit ?? self.limit
        hasSetup = true
        revision += 1
        if holder == nil { holder = Self.phoneTurn }
    }

    private func submit(_ request: RunSetupRequest, _ body: SetupJSON) -> RunSetupResponse {
        if let id = runs[request.idempotencyKey!] { return .ok(["optimization_id": id]) }
        if body["revision"].int != revision { return .error(409, "wizard.setup_draft.changed") }
        if let repositoryError, repositoryBlocks { return .error(409, repositoryError) }
        if balance <= 0 { return .error(402, "billing.insufficient_funds") }
        let usesKey = body["payments"].array!.contains { $0["token_source"].string == "byok" }
        if usesKey, !keyWorks { return .error(400, "billing.byok_missing_connection") }
        let id = "run-\(runs.count + 1)"
        runs[request.idempotencyKey!] = id
        hasSetup = false
        revision += 1
        return .ok(["optimization_id": id, "status": "pending"])
    }

    /// The exact shape of `ConnectorListResponse` for a phone, which gets only GitHub (SKY-1704).
    private var connectors: [String: Any] {
        func linked(_ value: String) -> Any { isGitHubConnected ? value : NSNull() }
        return [
            "connectors": [
                [
                    "provider": "github", "connected": isGitHubConnected, "status": linked(gitHubStatus),
                    "account_label": linked("octo"), "auth_method": linked("oauth"), "oauth_available": true,
                    "connected_at": linked("2026-12-27T10:00:00.123456+00:00"),
                ]
            ]
        ]
    }

    /// `load_run_setup`: the server reads no repository for a setup with an unsupported part or a wrong name, and
    /// then it lists a metric of the repository as missing.
    private var allMissing: [String] {
        let missing = (repository.isEmpty ? ["repository"] : []) + missing
        let isUnread =
            repositoryError != nil || unsupported.contains { $0 != "repository_secrets" }
            || !Set(missing).isDisjoint(with: ["repository", "commit"])
        return isUnread && !hasDraftMetric ? ["metric_code"] + missing : missing
    }

    /// `RunSetup.repository_blocks`
    private var repositoryBlocks: Bool {
        guard let repositoryError else { return false }
        return ["connectors.not_found", "connectors.rejected"].contains(repositoryError)
            || allMissing.contains("metric_code")
    }

    /// The exact shape of `SetupReviewResponse` (SKY-1718).
    private var review: [String: Any] {
        let credit: [String: Any] = ["token_source": "managed", "byok_provider": NSNull()]
        let key: [String: Any] = ["token_source": "byok", "byok_provider": "openai"]
        let choices = (balance > 0 ? [credit] : []) + (keyWorks ? [key] : [])
        let main: [String: Any] = [
            "role": "reflection_model", "name": model, "current": payment, "choices": choices,
        ]
        let isReady = allMissing.isEmpty && unsupported.isEmpty && !repositoryBlocks
        return [
            "conversation_id": "chat-1", "revision": revision, "name": "", "goal": "Make the parser faster",
            "background": "", "repository": repository, "repo_provider": "github", "branch": "main", "commit": "",
            "editable_paths": ["src"], "changed_files": ["metric.py"], "setup_command": "",
            "metric": [
                "kind": "python", "source": "draft", "text": "def score(): ...", "command": NSNull(),
                "model": NSNull(),
            ],
            "inputs": [
                "needed": true, "mode": "pairs", "source": "library", "label": "cases", "rows": 12,
                "input_fields": ["text"], "expected_field": "answer",
            ],
            "engine": engine, "sandbox_provider": NSNull(), "models": [main] + otherModels, "secrets": secrets,
            "is_private": true, "max_cost_cents": limit ?? NSNull(), "missing": allMissing, "unsupported": unsupported,
            "repository_error": repositoryError ?? NSNull(), "ready": isReady,
        ]
    }

    private func slot(changed: Bool) -> [String: Any] {
        // A phone gets each value blank.
        let secrets = typedSecrets.map { #"{"name":"\#($0)","value":"","allowedHosts":""}"# }.joined(separator: ",")
        let session =
            #"{"account":"dana","state":{"step":"task","level":"expert","task":{"repo":{"repository":"\#(repository)","branch":"main","commit":"","secrets":[\#(secrets)]}},"inputs":{"split":{"train":0.7},"shuffle":true,"rowCount":1},"optimizer":{"choice":"\#(engine)","reflectionModel":{"name":"\#(model)","token_source":"managed","max_tokens":9},"followsDefaults":{"taskModel":true,"reflectionModel":true},"budgetUncapped":false,"maxCostCents":null}}}"#
        return [
            "revision": revision, "changed": changed,
            "draft": !hasSetup ? NSNull() : [
                "left_at": 1_766_000_000_000, "chat": ["id": "c"], "staged_dataset_id": NSNull(),
                "values": ["skynet.wizard.session.v1": session, "skynet.wizard.screen.v1": "task"],
            ] as [String: Any],
        ]
    }

    static func wizardState(_ draft: SetupJSON) -> SetupJSON {
        let text = draft["values"]["skynet.wizard.session.v1"].string!
        return try! SetupJSON(data: Data(text.utf8))["state"]
    }

    /// The requests as `METHOD /path`, without the query.
    var log: [String] { requests.map { "\($0.method.rawValue) \($0.target.prefix { $0 != "?" })" } }
    func sent(_ line: String) -> [RunSetupRequest] {
        zip(log, requests).filter { $0.0 == line }.map(\.1)
    }
    var submits: [RunSetupRequest] { sent("POST /wizard/setup-draft/submit") }
}

func query(_ request: RunSetupRequest, _ name: String) -> String? {
    URLComponents(string: request.target)?.queryItems?.first { $0.name == name }?.value
}

extension RunSetupResponse {
    static func ok(_ json: [String: Any]) -> RunSetupResponse {
        RunSetupResponse(status: 200, body: try! JSONSerialization.data(withJSONObject: json))
    }
    static func error(_ status: Int, _ code: String) -> RunSetupResponse {
        RunSetupResponse(
            status: status,
            body: Data(#"{"code":"\#(code)","detail":"Add funds for $5 at https://pay.example"}"#.utf8))
    }
}

/// A clock that moves only when the test says so. A sleeper waits for `wake()`.
@MainActor
final class SetupClock {
    private(set) var sleeps: [Double] = []
    private var waiting: [AsyncStream<Void>.Continuation] = []

    var pace: RunSetupPace { RunSetupPace(sleep: { [weak self] in try await self?.wait($0) }) }
    var isWaiting: Bool { !waiting.isEmpty }

    private func wait(_ seconds: Double) async throws {
        sleeps.append(seconds)
        let (stream, continuation) = AsyncStream<Void>.makeStream()
        waiting.append(continuation)
        for await _ in stream {}
        try Task.checkCancellation()
    }

    func wake() {
        let sleepers = waiting
        waiting = []
        sleepers.forEach { $0.finish() }
    }
}

/// Holds an answer back until the test lets it go.
@MainActor
final class SetupGate {
    private var continuation: CheckedContinuation<Void, Never>?
    private var isOpen = false
    private(set) var isReached = false

    func pass() async {
        isReached = true
        if !isOpen { await withCheckedContinuation { continuation = $0 } }
    }

    func open() {
        isOpen = true
        continuation?.resume()
        continuation = nil
    }
}

@MainActor
func setupEventually(
    _ what: Comment, sourceLocation: SourceLocation = #_sourceLocation, _ check: () -> Bool
) async {
    for _ in 0..<2000 {
        if check() { return }
        try? await Task.sleep(for: .milliseconds(1))
    }
    Issue.record(what, sourceLocation: sourceLocation)
}

@MainActor
final class FakeSheet: GitHubSignInSheet {
    var answer: (URL) async throws -> URL? = { _ in nil }
    private(set) var opened: [(url: URL, scheme: String)] = []

    func open(_ url: URL, callbackScheme: String) async throws -> URL? {
        opened.append((url, callbackScheme))
        return try await answer(url)
    }
}
