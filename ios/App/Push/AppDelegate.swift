import SkynetCore
import UIKit
import UserNotifications

/// Gives the push events of iOS to `PushCenter`.
final class AppDelegate: NSObject, UIApplicationDelegate {
    /// `SkynetApp` sets it before iOS makes this object.
    static var push: PushCenter?

    func application(
        _ application: UIApplication,
        didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil
    ) -> Bool {
        // Before the launch ends. Later, iOS drops the tap that started the app.
        UNUserNotificationCenter.current().delegate = self
        return true
    }

    func application(
        _ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data
    ) {
        Self.push?.tokenChanged(deviceToken)
    }
}

/// iOS calls these methods on the main thread.
extension AppDelegate: UNUserNotificationCenterDelegate {
    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter, willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        let target = PushTarget(userInfo: notification.request.content.userInfo)
        let isShown = MainActor.assumeIsolated { Self.push?.arrived(target) ?? false }
        completionHandler(isShown ? [.banner, .list, .sound, .badge] : [])
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        let target = PushTarget(userInfo: response.notification.request.content.userInfo)
        MainActor.assumeIsolated { Self.push?.tapped(target) }
        completionHandler()
    }
}
