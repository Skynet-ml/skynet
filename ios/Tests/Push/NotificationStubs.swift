import Foundation
import SkynetCore

let stubAccount = NotificationAccount(username: "ann", sessionID: "link-a")

/// Gives a fixed answer for each call. A call without an answer gets 503.
struct StubTransport: NotificationTransport {
    var answers: [String: String] = [:]

    func send(_ request: NotificationRequest, as account: NotificationAccount) async throws -> Data {
        guard let answer = answers["\(request.method) \(request.path)"] else {
            throw NotificationTransportError.status(503)
        }
        return Data(answer.utf8)
    }
}

struct StubSystem: NotificationSystem {
    var status = PushAuthorization.notDetermined

    func authorization() async -> PushAuthorization { status }
    func requestAuthorization() async -> Bool { false }
    func registerForRemoteNotifications() async {}
    func setBadge(_ count: Int) {}
    func removeDelivered() {}
}

func stubPermission(_ status: PushAuthorization, store: any NotificationStore) -> PushPermission {
    let system = StubSystem(status: status)
    let registrar = DeviceRegistrar(
        transport: StubTransport(), system: system, store: store,
        environment: .sandbox, appVersion: "1.0", locale: "en")
    return PushPermission(system: system, store: store, registrar: registrar)
}

/// Waits up to five seconds for a change that another task makes.
@MainActor func eventually(_ condition: () -> Bool) async -> Bool {
    for _ in 0..<500 {
        if condition() { return true }
        try? await Task.sleep(for: .milliseconds(10))
    }
    return condition()
}
