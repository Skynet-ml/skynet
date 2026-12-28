import Foundation
#if canImport(Security)
import Security
#endif

/// Keeps the session across starts, as one value, so that a save changes all of it or nothing.
public protocol TokenStore: Sendable {
    /// Returns nil only when there is no session. It throws when the store cannot be read now,
    /// for example while the phone is locked.
    func load() throws -> Data?
    func save(_ data: Data) throws
    func clear() throws
}

/// Remembers that this installation started before. iOS deletes it with the app, but keeps Keychain items.
public protocol InstallMarker: Sendable {
    var isSet: Bool { get }
    func set()
}

public struct UserDefaultsInstallMarker: InstallMarker {
    private static let key = "session.installed"

    public init() {}

    public var isSet: Bool { UserDefaults.standard.bool(forKey: Self.key) }

    public func set() { UserDefaults.standard.set(true, forKey: Self.key) }
}

#if canImport(Security)
public struct KeychainError: Error, Equatable {
    public let status: OSStatus
}

/// One Keychain item that stays on this device and opens only while the phone is unlocked.
public struct KeychainTokenStore: TokenStore {
    private let service: String

    /// - Parameter service: The bundle id, so that the staging app and the production app do not share an item.
    public init(service: String) {
        self.service = service
    }

    private var item: [CFString: Any] {
        [
            kSecClass: kSecClassGenericPassword,
            kSecAttrService: service,
            kSecAttrAccount: "session",
            kSecUseDataProtectionKeychain: true,
        ]
    }

    public func load() throws -> Data? {
        var query = item
        query[kSecReturnData] = true
        query[kSecMatchLimit] = kSecMatchLimitOne
        var result: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        if status == errSecItemNotFound { return nil }
        guard status == errSecSuccess else { throw KeychainError(status: status) }
        return result as? Data
    }

    public func save(_ data: Data) throws {
        let value: [CFString: Any] = [
            kSecValueData: data,
            kSecAttrAccessible: kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
        ]
        // Update first: a delete and an add would lose the session if the app stops between them.
        var status = SecItemUpdate(item as CFDictionary, value as CFDictionary)
        if status == errSecItemNotFound {
            status = SecItemAdd(item.merging(value) { $1 } as CFDictionary, nil)
        }
        guard status == errSecSuccess else { throw KeychainError(status: status) }
    }

    public func clear() throws {
        let status = SecItemDelete(item as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else { throw KeychainError(status: status) }
    }
}
#endif
