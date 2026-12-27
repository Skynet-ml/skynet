import Foundation

@testable import SkynetCore

/// The setup draft of one chat, with the rules of `setup_draft.py` and `phone_setup.py`: a revision, an edit
/// lease of 30 seconds, and the parts that a phone may not write.
@MainActor
final class FakeDraftServer: RunSetupConnection {
    struct Offline: Error {}
    nonisolated private static let key = "skynet.wizard.session.v1"

    var now = Date(timeIntervalSince1970: 1_790_000_000)
    var isOnline = true
    /// The server saves, but the answer does not arrive.
    var losesNextSave = false
    /// Runs one time, just before the next save arrives.
    var beforeSave: (() -> Void)?
    private(set) var revision = 0
    private(set) var draft: [String: Any]?
    private(set) var requests: [RunSetupRequest] = []
    private var lease: (holder: String, until: Date)?

    nonisolated func send(_ request: RunSetupRequest) async throws -> RunSetupResponse {
        guard let response = await answer(request) else { throw Offline() }
        return response
    }

    private func answer(_ request: RunSetupRequest) -> RunSetupResponse? {
        requests.append(request)
        guard isOnline else { return nil }
        let body = request.body.flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any] ?? [:]
        switch "\(request.method.rawValue) \(request.target.prefix { $0 != "?" })" {
        case "GET /wizard/setup-draft": return .ok(slot(changed: false))
        case "POST /wizard/setup-draft/lock":
            let writer = body["writer"] as! String
            let isHeld = take(writer)
            return .ok(["held": isHeld, "holder": lease!.holder, "agent": lease!.holder == "agent:turn"])
        case "PUT /wizard/setup-draft":
            let before = beforeSave
            beforeSave = nil
            before?()
            guard holder == nil || holder == query(request, "writer") else {
                return .error(409, "wizard.setup_draft.locked")
            }
            guard query(request, "base_revision") == "\(revision)" else { return .ok(slot(changed: false)) }
            guard Self.phoneMayWrite(Self.state(body), over: draft.map(Self.state)) else {
                return .error(403, "auth.phone_route_not_allowed")
            }
            revision += 1
            draft = body
            defer { losesNextSave = false }
            return losesNextSave ? nil : .ok(slot(changed: true))
        default: return .error(404, "unknown")
        }
    }

    private var holder: String? { lease.flatMap { $0.until > now ? $0.holder : nil } }

    private func take(_ writer: String) -> Bool {
        guard holder == nil || holder == writer else { return false }
        lease = (writer, now + 30)
        return true
    }

    private func slot(changed: Bool) -> [String: Any] {
        ["revision": revision, "changed": changed, "draft": draft.map(Self.forPhone) ?? NSNull()]
    }

    /// `phone_draft_values`: a phone gets each typed secret without its value.
    private static func forPhone(_ draft: [String: Any]) -> [String: Any] {
        var (draft, state) = (draft, state(draft))
        guard var task = state["task"] as? [String: Any], var repo = task["repo"] as? [String: Any],
            let secrets = repo["secrets"] as? [[String: Any]]
        else { return draft }
        repo["secrets"] = secrets.map { $0.merging(["value": ""]) { $1 } }
        task["repo"] = repo
        state["task"] = task
        let text = try! JSONSerialization.data(withJSONObject: ["account": "dana", "state": state])
        draft["values"] = [key: String(decoding: text, as: UTF8.self)]
        return draft
    }

    nonisolated private static func state(_ draft: [String: Any]) -> [String: Any] {
        let text = (draft["values"] as! [String: String])[key]!
        return (try! JSONSerialization.jsonObject(with: Data(text.utf8)) as! [String: Any])["state"] as! [String: Any]
    }

    /// `check_phone_draft`, for the parts that a patch can touch.
    nonisolated static func phoneMayWrite(_ new: [String: Any], over old: [String: Any]?) -> Bool {
        func part(_ state: [String: Any]?) -> (deleted: [String], created: String?, folder: String?) {
            let repo = (state?["task"] as? [String: Any])?["repo"] as? [String: Any] ?? [:]
            let isCreated = repo["createdBySkynet"] as? Bool ?? false
            return (
                (state?["workspace"] as? [String: Any])?["deleted"] as? [String] ?? [],
                isCreated ? "\(repo["provider"] ?? "")/\(repo["repository"] ?? "")" : nil,
                repo["localPath"] as? String
            )
        }
        let (after, before) = (part(new), part(old))
        let models = ["taskModel", "reflectionModel"].map { (new["optimizer"] as! [String: Any])[$0] }
        return (after.deleted.isEmpty || after.deleted == before.deleted)
            && (after.created == nil || after.created == before.created)
            && (after.folder == nil || after.folder == before.folder)
            && models.allSatisfy { ($0 as? [String: Any])?["api_base"] == nil }
    }

    // MARK: The web page of the same chat

    var state: [String: Any]? { draft.map(Self.state) }
    var saves: [RunSetupRequest] { requests.filter { $0.method == .put } }

    /// The person or the open page changes the setup in the browser.
    func web(_ change: (inout RunSetupState) -> Void) {
        _ = take("page-1")
        var setup = RunSetupState(state ?? RunSetupState.new)
        change(&setup)
        store(setup.json)
    }

    func store(_ state: [String: Any], by time: Date? = nil) {
        let text = try! JSONSerialization.data(withJSONObject: ["account": "dana", "state": state])
        revision += 1
        draft = [
            "left_at": Int((time ?? now).timeIntervalSince1970 * 1000), "chat": NSNull(),
            "staged_dataset_id": NSNull(), "values": [Self.key: String(decoding: text, as: UTF8.self)],
        ]
    }

    /// The web page closes, or the browser goes to the background.
    func webLeaves() { now += 31 }
    func agentTakesLease() { lease = ("agent:turn", now + 60) }
    func startsRun() { (revision, draft) = (revision + 1, nil) }

    subscript(slice: String, name: String) -> Any? { (state?[slice] as? [String: Any])?[name] }
    var repository: String? { (self["task", "repo"] as? [String: Any])?["repository"] as? String }
}
