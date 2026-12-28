import SkynetCore

/// The parts that a test or the development build can replace.
struct AppEnvironment: Sendable {
    let transport: any SessionTransport
    let session: PhoneSession
    let makeSignInFlow: @Sendable () -> SignInFlow
    /// `CFBundleShortVersionString`.
    let appVersion: String
    var notificationSystem: any NotificationSystem = AppNotificationSystem()
    var notificationStore: any NotificationStore = AppNotificationStore()
}
