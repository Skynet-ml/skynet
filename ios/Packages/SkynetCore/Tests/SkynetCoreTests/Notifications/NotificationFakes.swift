import Foundation
import Testing

@testable import SkynetCore

let notificationAnn = SessionAccount(id: "link-a", email: "ann", name: "")
let notificationBen = SessionAccount(id: "link-b", email: "ben", name: "")

/// A server in memory with the rules of the notification routes that these tests need.
actor NotificationFakeServer: NotificationTransport {
    struct Item {
        var id: String
        var event = "finished"
        var link: String?
        var read = false
    }

    /// Newest first.
    var items: [Item] = []
    var grid: [String: [String: Bool]] = [:]
    /// The server has a key of Apple.
    var isConfigured: Bool? = true
    /// Token -> session, as the unique token column gives it.
    private(set) var devices: [String: SessionAccount] = [:]
    private(set) var log: [String] = []
    private(set) var bodies: [String] = []
    private(set) var timeouts: [TimeInterval] = []
    private var revoked: Set<SessionAccount> = []
    private var failures: [String: Int] = [:]
    private var held: Set<String> = []
    private var waiting: [CheckedContinuation<Void, Never>] = []
    private let pageSize = 3

    func set(items: [Item]) { self.items = items }
    func add(_ item: Item) { items.insert(item, at: 0) }
    func drop(_ id: String) { items.removeAll { $0.id == id } }
    func set(isConfigured: Bool?) { self.isConfigured = isConfigured }
    func set(grid: [String: [String: Bool]]) { self.grid = grid }
    /// Each call that starts with `call` gets `status` until `fail(call, nil)`.
    func fail(_ call: String, _ status: Int?) { failures[call] = status }
    /// Each call that starts with `call` waits for `release`, also after a cancel.
    func hold(_ call: String) { held.insert(call) }
    func release() {
        held = []
        waiting.forEach { $0.resume() }
        waiting = []
    }
    func revoke(_ account: SessionAccount) {
        log.append("revoke \(account.email)")
        revoked.insert(account)
        devices = devices.filter { $0.value != account }
    }
    func count(_ call: String) -> Int { log.filter { $0.hasPrefix(call) }.count }
    func waitFor(_ call: String, times: Int = 1) async {
        await notificationEventually { await self.count(call) >= times }
    }

    func send(_ request: SessionRequest, as account: SessionAccount) async throws -> Data {
        let parts = request.path.split(separator: "?")
        let call = "\(request.method) \(parts[0])"
        log.append("\(call) \(account.email)")
        bodies.append(request.body.map { String(decoding: $0, as: UTF8.self) } ?? "")
        timeouts.append(request.timeout)
        if held.contains(where: call.hasPrefix) { await withCheckedContinuation { waiting.append($0) } }
        if revoked.contains(account) { throw NotificationTransportError.status(401) }
        if let failure = failures.first(where: { call.hasPrefix($0.key) }) {
            throw NotificationTransportError.status(failure.value)
        }
        return try answer(request, call, account)
    }

    private func answer(_ request: SessionRequest, _ call: String, _ account: SessionAccount) throws -> Data {
        switch call {
        case "GET /notifications":
            let cursor = request.path.split(separator: "=").dropFirst().first.map(String.init)
            // A cursor is a position and not an index, as on the server.
            let start = cursor.map { mark in items.firstIndex { $0.id < mark } ?? items.count } ?? 0
            let page = Array(items[start...].prefix(pageSize))
            let more = start + page.count < items.count
            return try json([
                "items": page.map(row), "next_cursor": more ? page.last!.id : NSNull(),
            ])
        case "GET /notifications/unread-count":
            return try json(["focused": 0, "everything": items.filter { !$0.read }.count])
        case "DELETE /notifications":
            defer { items = [] }
            return try json(["removed": items.count])
        case "PUT /notifications/push/devices":
            let body = try JSONSerialization.jsonObject(with: request.body!) as! [String: Any]
            devices = devices.filter { $0.value != account }
            devices[body["token"] as! String] = account
            return try json([:])
        case "DELETE /notifications/push/devices":
            devices = devices.filter { $0.value != account }
            return try json([:])
        case "GET /account/notification-preferences":
            return try json(preferences)
        case "PATCH /account/notification-preferences":
            let body = try JSONDecoder().decode(PreferenceGrid.self, from: request.body!)
            for (event, cells) in body.grid { grid[event, default: [:]].merge(cells) { $1 } }
            return try json(preferences)
        default:
            let parts = request.path.split(separator: "/")
            guard let index = items.firstIndex(where: { $0.id == parts[1] }) else {
                throw NotificationTransportError.status(404)
            }
            if request.method == "DELETE" { items.remove(at: index) } else { items[index].read = true }
            return try json(["marked": 1])
        }
    }

    private var preferences: [String: Any] {
        var answer: [String: Any] = ["grid": grid, "hold_minutes": 10, "held_channels": ["email"]]
        answer["ios_configured"] = isConfigured
        return answer
    }

    private func row(_ item: Item) -> [String: Any] {
        // The id is also the time, in microseconds. So all items are in one second.
        let time = String(format: "%06d", Int(item.id) ?? 0)
        return [
            "id": item.id, "event_type": item.event, "optimization_id": NSNull(), "title": "A run",
            "facts": [String: Any](), "link": item.link ?? NSNull(), "focused": true, "urgent": false,
            "created_at": "2026-01-02T03:04:05.\(time)Z",
            "read_at": item.read ? "2026-01-02T03:04:05Z" : NSNull(),
        ]
    }

    private func json(_ value: [String: Any]) throws -> Data {
        try JSONSerialization.data(withJSONObject: value)
    }
}

final class NotificationFakeSystem: NotificationSystem, @unchecked Sendable {
    private let lock = NSLock()
    private var status: PushAuthorization
    private var grants: Bool
    private var _prompts = 0
    private var _registrations = 0
    private var _badges: [Int] = []
    private var _cleared = 0

    init(_ status: PushAuthorization, grants: Bool = true) {
        self.status = status
        self.grants = grants
    }

    var prompts: Int { lock.withLock { _prompts } }
    var registrations: Int { lock.withLock { _registrations } }
    var badges: [Int] { lock.withLock { _badges } }
    var cleared: Int { lock.withLock { _cleared } }
    func set(_ status: PushAuthorization) { lock.withLock { self.status = status } }

    func authorization() async -> PushAuthorization { lock.withLock { status } }
    func requestAuthorization() async -> Bool {
        lock.withLock {
            _prompts += 1
            status = grants ? .allowed : .denied
            return grants
        }
    }
    func registerForRemoteNotifications() async { lock.withLock { _registrations += 1 } }
    func setBadge(_ count: Int) { lock.withLock { _badges.append(count) } }
    func removeDelivered() { lock.withLock { _cleared += 1 } }
}

final class NotificationFakeStore: NotificationStore, @unchecked Sendable {
    private let lock = NSLock()
    private var _declined = false
    private var _owner: String?

    var declined: Bool {
        get { lock.withLock { _declined } }
        set { lock.withLock { _declined = newValue } }
    }
    var deviceOwner: String? {
        get { lock.withLock { _owner } }
        set { lock.withLock { _owner = newValue } }
    }
}

/// Waits up to five seconds, so that a broken rule fails a test and does not stop the suite.
func notificationEventually(_ condition: @Sendable () async -> Bool) async {
    for _ in 0..<5000 {
        if await condition() { return }
        try? await Task.sleep(for: .milliseconds(1))
    }
    Issue.record("The condition did not become true")
}

func makeNotificationRegistrar(
    _ server: NotificationFakeServer, _ system: NotificationFakeSystem, _ store: NotificationFakeStore,
    locale: String = "en"
) -> DeviceRegistrar {
    DeviceRegistrar(
        transport: server, system: system, store: store, environment: .sandbox, appVersion: "1.0", locale: locale)
}
