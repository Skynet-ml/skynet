import Foundation
@testable import SkynetCore

let providerKeysMarker = "sk-test-marker-only-0001"

/// Follows the key routes of the server.
actor ProviderKeysServer: SessionTransport {
    enum Fault {
        /// The server does the work, but its answer does not arrive.
        case answerIsLost
        case requestIsLost
        case answer(Int, String)
        /// The server does the work, and then a gateway answers with this status and no code.
        case gateway(Int)
    }

    struct Saved: Equatable {
        var id: String
        var provider = "openai"
        var last4 = "0001"
        var status = "verified"
        var disabled = false

        var json: String {
            """
            {"id": "\(id)", "provider": "\(provider)", "label": "Work", "last4": "\(last4)", "api_base": null,
             "status": "\(status)", "added_at": "2026-12-27T00:00:00+00:00", "disabled": \(disabled),
             "sort_order": 0, "shown_length": 16}
            """
        }
    }

    private(set) var saved: [Saved] = []
    private(set) var requests: [SessionRequest] = []
    /// The verdict of the provider for the next tests.
    private var verdict = "verified"
    private var faults: [String: Fault] = [:]
    private var held: [(call: String, open: CheckedContinuation<Void, Never>)] = []
    private var isHeld: Set<String> = []

    func save(_ keys: [Saved]) { saved = keys }
    func set(verdict: String) { self.verdict = verdict }
    /// Applies once, to the next call such as `GET /billing/byok/keys`.
    func fail(_ call: String, _ fault: Fault) { faults[call] = fault }
    func count(_ call: String) -> Int { requests.filter { Self.name($0) == call }.count }

    /// Keeps the answers of the next calls back. The server does the work at once.
    func hold(_ call: String) { isHeld.insert(call) }
    func waitForHeld(_ count: Int) async { while held.count < count { await Task.yield() } }
    /// Sends the answer of the held call with this place in the order of arrival.
    func release(_ index: Int) { held.remove(at: index).open.resume() }
    func stopHolding() { isHeld = [] }

    static func name(_ request: SessionRequest) -> String { "\(request.method) \(request.path)" }

    func send(_ request: SessionRequest) async throws -> SessionResponse {
        requests.append(request)
        let name = Self.name(request)
        let fault = faults.removeValue(forKey: name)
        if case .requestIsLost = fault { throw URLError(.timedOut) }
        if case .answer(let status, let body) = fault {
            return SessionResponse(status: status, body: Data(body.utf8))
        }
        let response = answer(request)
        if isHeld.contains(name) { await withCheckedContinuation { held.append((name, $0)) } }
        if case .answerIsLost = fault { throw URLError(.networkConnectionLost) }
        if case .gateway(let status) = fault { return Self.json(status, "<html>") }
        return response
    }

    private func answer(_ request: SessionRequest) -> SessionResponse {
        let parts = request.path.split(separator: "/").map(String.init)
        guard parts.starts(with: ["billing", "byok", "keys"]) else { return Self.json(404, "{}") }
        let index = saved.firstIndex { parts.count > 3 && $0.id == parts[3] }
        switch (request.method, parts.count) {
        case ("GET", 3):
            return list()
        case ("POST", 3):
            let body = request.body.flatMap { try? JSONDecoder().decode([String: String].self, from: $0) } ?? [:]
            saved.append(
                Saved(id: "new-\(requests.count)", provider: body["provider"]!, last4: String(body["secret"]!.suffix(4))))
            return Self.json(201, saved.last!.json)
        case ("POST", 5):
            guard let index else { return FakeServer.problem(404, "billing.byok_key_not_found") }
            saved[index].status = verdict
            return Self.json(200, saved[index].json)
        case ("DELETE", 4):
            if let index { saved.remove(at: index) }
            return list()
        default:
            return Self.json(405, "{}")
        }
    }

    private func list() -> SessionResponse {
        let keys = saved.map(\.json).joined(separator: ",")
        return Self.json(200, #"{"keys": [\#(keys)], "openrouter_oauth_available": true}"#)
    }

    private static func json(_ status: Int, _ text: String) -> SessionResponse {
        SessionResponse(status: status, body: Data(text.utf8))
    }
}

func providerKeysForm(_ secret: String = providerKeysMarker, label: String = "") -> ProviderKeyForm {
    var form = ProviderKeyForm()
    form.provider = KeyProvider.all.first { $0.id == "openai" }
    form.label = label
    form.secret.text = secret
    return form
}
