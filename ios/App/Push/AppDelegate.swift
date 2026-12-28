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

    /// A silent push says that a request has an answer, so its notification must go away.
    func application(
        _ application: UIApplication, didReceiveRemoteNotification userInfo: [AnyHashable: Any],
        fetchCompletionHandler completionHandler: @escaping (UIBackgroundFetchResult) -> Void
    ) {
        guard let event = ComputerPushTarget.answeredEvent(userInfo: userInfo) else { return completionHandler(.noData) }
        let center = UNUserNotificationCenter.current()
        center.removeDeliveredNotifications(withIdentifiers: [event])
        // The removal runs later in another process, and iOS can stop the app after the handler. The list comes after it.
        Task {
            _ = await center.deliveredNotifications()
            completionHandler(.newData)
        }
    }
}

/// iOS calls these methods on the main thread.
extension AppDelegate: UNUserNotificationCenterDelegate {
    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter, willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        let userInfo = notification.request.content.userInfo
        let computer = ComputerPushTarget(userInfo: userInfo)
        let target = PushTarget(userInfo: userInfo)
        let isShown = MainActor.assumeIsolated {
            if let computer { Self.push?.arrived(computer) ?? false } else { Self.push?.arrived(target) ?? false }
        }
        completionHandler(isShown ? [.banner, .list, .sound, .badge] : [])
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        let userInfo = response.notification.request.content.userInfo
        let computer = ComputerPushTarget(userInfo: userInfo)
        let target = PushTarget(userInfo: userInfo)
        MainActor.assumeIsolated {
            if let computer { Self.push?.tapped(computer) } else { Self.push?.tapped(target) }
        }
        completionHandler()
    }
}
