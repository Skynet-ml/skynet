import SkynetCore
import UIKit
import UserNotifications

/// The notification functions of iOS. The closures give only plain values to the tasks.
struct AppNotificationSystem: NotificationSystem {
    func authorization() async -> PushAuthorization {
        await withCheckedContinuation { continuation in
            UNUserNotificationCenter.current().getNotificationSettings { settings in
                continuation.resume(returning: PushAuthorization(settings.authorizationStatus))
            }
        }
    }

    func requestAuthorization() async -> Bool {
        await withCheckedContinuation { continuation in
            UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .badge, .sound]) { granted, _ in
                continuation.resume(returning: granted)
            }
        }
    }

    func registerForRemoteNotifications() async {
        await MainActor.run { UIApplication.shared.registerForRemoteNotifications() }
    }

    func setBadge(_ count: Int) {
        UNUserNotificationCenter.current().setBadgeCount(count, withCompletionHandler: nil)
    }

    func removeDelivered() {
        UNUserNotificationCenter.current().removeAllDeliveredNotifications()
    }
}

extension PushAuthorization {
    init(_ status: UNAuthorizationStatus) {
        switch status {
        case .notDetermined: self = .notDetermined
        case .authorized, .provisional, .ephemeral: self = .allowed
        case .denied: self = .denied
        @unknown default: self = .denied
        }
    }
}
