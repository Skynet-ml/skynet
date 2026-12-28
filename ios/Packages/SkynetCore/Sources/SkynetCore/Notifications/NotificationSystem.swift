public enum PushAuthorization: Sendable {
    case notDetermined, denied, allowed
}

/// The notification functions of iOS.
public protocol NotificationSystem: Sendable {
    func authorization() async -> PushAuthorization
    /// Shows the system prompt. Returns true when the person allows notifications.
    func requestAuthorization() async -> Bool
    /// Asks iOS for the device token. The app gives it to `DeviceRegistrar.tokenChanged`.
    func registerForRemoteNotifications() async
    /// Not async, so that two counts keep their order.
    func setBadge(_ count: Int)
    func removeDelivered()
}

/// Small values that stay after the app closes.
public protocol NotificationStore: AnyObject, Sendable {
    /// The person said no to the sentence before the system prompt.
    var declined: Bool { get set }
    /// The username whose notifications can be on this phone.
    var deviceOwner: String? { get set }
}
