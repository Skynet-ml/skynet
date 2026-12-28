#if DEVELOPMENT
import Foundation
import SkynetCore

/// The run setup part of the server inside the app for the smoke test. `App/Development/FakeServer.swift` has no
/// such routes. Only development builds have it.
///
/// GitHub is connected, and each chat has a complete setup. One key starts one run.
actor RunSetupFakeServer: RunSetupConnection {
    /// Nil when the app runs with the real server.
    static let launched = ProcessInfo.processInfo.arguments.contains("-fakeServer") ? RunSetupFakeServer() : nil

    private(set) var runs: [String] = []

    func send(_ request: RunSetupRequest) async throws -> RunSetupResponse {
        switch request.target.prefix(while: { $0 != "?" }) {
        case "/connectors":
            let gitHub: [String: Any] = [
                "provider": "github", "connected": true, "status": "connected", "account_label": "octo",
                "auth_method": "oauth", "oauth_available": true, "connected_at": "2026-12-27T10:00:00+00:00",
            ]
            return try Self.json(["connectors": [gitHub]])
        case "/connectors/github/repos":
            return try Self.json(["repositories": [["full_name": "octo/parser", "private": false]]])
        case "/connectors/github/branches":
            return try Self.json(["default_branch": "main", "branches": ["main"]])
        case "/wizard/setup-draft":
            return try Self.json(["revision": 0, "changed": false, "draft": NSNull()])
        case "/wizard/setup-draft/lock":
            return try Self.json(["held": true, "holder": "phone", "agent": false, "expires_at": NSNull()])
        case "/wizard/setup-draft/review":
            let credit = ["token_source": "managed"]
            let model: [String: Any] = [
                "role": "reflection_model", "name": "openai/test", "current": credit, "choices": [credit],
            ]
            return try Self.json([
                "revision": 1, "goal": "Make the parser faster", "repository": "octo/parser", "branch": "main",
                "metric": ["kind": "python", "text": "def score(): ..."], "inputs": ["needed": false],
                "engine": "auto", "models": [model], "max_cost_cents": 300, "ready": true,
            ])
        case "/wizard/setup-draft/submit":
            guard let key = request.idempotencyKey else { return RunSetupResponse(status: 400, body: Data()) }
            if !runs.contains(key) { runs.append(key) }
            return try Self.json(["optimization_id": "run-\((runs.firstIndex(of: key) ?? 0) + 1)"])
        case "/billing/wallet":
            return try Self.json(["balance_cents": 1000])
        case "/blackbox/engines":
            return try Self.json(["auto_available": true, "engines": [Any]()])
        case "/models", "/billing/byok/models":
            return try Self.json(["models": [Any]()])
        default:
            return RunSetupResponse(status: 404, body: Data())
        }
    }

    private static func json(_ value: [String: Any]) throws -> RunSetupResponse {
        RunSetupResponse(status: 200, body: try JSONSerialization.data(withJSONObject: value))
    }
}
#endif
