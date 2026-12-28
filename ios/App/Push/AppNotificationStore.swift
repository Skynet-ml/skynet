import Foundation
import SkynetCore

/// Keeps the two notification values in the user defaults. A new install starts without them.
final class AppNotificationStore: NotificationStore {
    private let suiteName: String?

    /// - Parameter suiteName: another store, for tests.
    init(suiteName: String? = nil) {
        self.suiteName = suiteName
    }

    var declined: Bool {
        get { defaults.bool(forKey: "push.declined") }
        set { defaults.set(newValue, forKey: "push.declined") }
    }

    var deviceOwner: String? {
        get { defaults.string(forKey: "push.deviceOwner") }
        set { defaults.set(newValue, forKey: "push.deviceOwner") }
    }

    private var defaults: UserDefaults {
        suiteName.flatMap { UserDefaults(suiteName: $0) } ?? .standard
    }
}
