import Foundation
import SkynetCore

let stubNotificationAccount = SessionAccount(id: "link-a", email: "ann@example.com", name: "Ann")

/// Gives a fixed answer for each call. A call without an answer gets 503.
struct StubNotificationTransport: NotificationTransport {
    var answers: [String: String] = [:]

    func send(_ request: SessionRequest, as account: SessionAccount) async throws -> Data {
        guard let answer = answers["\(request.method) \(request.path)"] else {
            throw NotificationTransportError.status(503)
        }
        return Data(answer.utf8)
    }
}

struct StubNotificationSystem: NotificationSystem {
    var status = PushAuthorization.notDetermined

    func authorization() async -> PushAuthorization { status }
    func requestAuthorization() async -> Bool { false }
    func registerForRemoteNotifications() async {}
    func setBadge(_ count: Int) {}
    func removeDelivered() {}
}

func stubPushPermission(_ status: PushAuthorization, store: any NotificationStore) -> PushPermission {
    let system = StubNotificationSystem(status: status)
    let registrar = DeviceRegistrar(
        transport: StubNotificationTransport(), system: system, store: store,
        environment: .sandbox, appVersion: "1.0", locale: "en")
    return PushPermission(system: system, store: store, registrar: registrar)
}

/// Waits up to five seconds for a change that another task makes.
@MainActor func pushEventually(_ condition: () -> Bool) async -> Bool {
    for _ in 0..<500 {
        if condition() { return true }
        try? await Task.sleep(for: .milliseconds(10))
    }
    return condition()
}
