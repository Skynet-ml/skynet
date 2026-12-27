/// A screen that a notification can open.
public enum PushTarget: Hashable, Sendable {
    case chat(String)
    case run(String)
    case inbox

    /// Accepts only the two exact forms that the server and the web use. Each other text
    /// opens the Inbox. Nothing is decoded, so an encoded trick is never a valid id.
    public init(path: String?) {
        if let id = Self.id(in: path, after: "/optimizations/") {
            self = .run(id)
        } else if let id = Self.id(in: path, after: "/chat?chat=") {
            self = .chat(id)
        } else {
            self = .inbox
        }
    }

    private static func id(in path: String?, after prefix: String) -> String? {
        // Bytes, not characters: String comparison treats some different Unicode texts as equal.
        guard let bytes = path?.utf8, bytes.starts(with: prefix.utf8) else { return nil }
        let id = bytes.dropFirst(prefix.utf8.count)
        // The server's id columns hold 36 characters.
        guard (1...36).contains(id.count), id.allSatisfy(isIDByte) else { return nil }
        return String(decoding: id, as: UTF8.self)
    }

    private static func isIDByte(_ byte: UInt8) -> Bool {
        switch byte {
        case UInt8(ascii: "a")...UInt8(ascii: "z"), UInt8(ascii: "A")...UInt8(ascii: "Z"),
            UInt8(ascii: "0")...UInt8(ascii: "9"), UInt8(ascii: "-"), UInt8(ascii: "_"):
            true
        default:
            false
        }
    }
}

extension PushTarget {
    /// The target in the `userInfo` of a push.
    public init(userInfo: [AnyHashable: Any]) {
        self.init(path: userInfo["path"] as? String)
    }

    /// Whether a push that arrives in front shows a banner.
    ///
    /// - Parameters:
    ///   - visible: the chat or run on the screen.
    ///   - owner: `NotificationStore.deviceOwner`.
    ///   - account: the account that is signed in.
    public func showsBanner(visible: PushTarget?, owner: String?, account: NotificationAccount?) -> Bool {
        guard let account, owner == account.username else { return false }
        return self == .inbox || self != visible
    }
}

/// Keeps a tapped target until the app has its screens and an account.
public struct PendingPush: Sendable {
    private var waiting: (target: PushTarget, owner: String?)?

    public init() {}

    /// - Parameter owner: `NotificationStore.deviceOwner` at the time of the tap. The payload names no account.
    public mutating func tapped(_ target: PushTarget, owner: String?) {
        waiting = (target, owner)
    }

    /// Call when the screens are ready, and again after a sign-in. Gives each target one time.
    /// A target of another account is dropped. Without a known owner, the Inbox opens.
    public mutating func take(for account: NotificationAccount?) -> PushTarget? {
        guard let account, let (target, owner) = waiting else { return nil }
        waiting = nil
        guard let owner else { return .inbox }
        return owner == account.username ? target : nil
    }
}
