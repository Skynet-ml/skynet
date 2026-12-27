import CryptoKit
import Foundation
import LocalAuthentication
import Security
import SkynetCore
import UIKit

enum SecureEnclaveKeyError: Error {
    case noAccessControl
    /// The person did not open the command key, or its time is over.
    case locked
}

/// The key that signs sessions. It asks the person nothing, so a reconnect is silent.
///
/// `dataRepresentation` is an encrypted form that only this Secure Enclave can
/// read. Store it with `kSecAttrAccessibleWhenUnlockedThisDeviceOnly` and never
/// with `kSecAttrSynchronizable`.
struct SecureEnclaveDeviceKey: RemoteKeySigner {
    private let key: SecureEnclave.P256.Signing.PrivateKey

    init() throws {
        key = try SecureEnclave.P256.Signing.PrivateKey(accessControl: accessControl(flags: .privateKeyUsage))
    }

    init(dataRepresentation: Data) throws {
        key = try SecureEnclave.P256.Signing.PrivateKey(dataRepresentation: dataRepresentation)
    }

    var dataRepresentation: Data { key.dataRepresentation }
    var publicKey: Data { key.publicKey.x963Representation }

    func signature(for data: Data) async throws -> Data {
        try key.signature(for: data).rawRepresentation
    }
}

/// The key that needs Face ID or the passcode.
///
/// `open` asks once and is valid for at most 5 minutes. `end` stops it, and so
/// do a move to the background and the lock of the phone. `signatureAskingAgain` always asks.
actor SecureEnclaveCommandKey: RemoteKeySigner {
    static let maxOpenTime = Duration.seconds(5 * 60)

    nonisolated let dataRepresentation: Data
    nonisolated let publicKey: Data
    private var opened: (context: LAContext, until: ContinuousClock.Instant)?
    private var timer: Task<Void, Never>?
    private var observers: [any NSObjectProtocol] = []
    private var endCount = 0

    init() throws {
        try self.init(key: .init(accessControl: accessControl(flags: [.privateKeyUsage, .userPresence])))
    }

    init(dataRepresentation: Data) throws {
        try self.init(key: .init(dataRepresentation: dataRepresentation))
    }

    private init(key: SecureEnclave.P256.Signing.PrivateKey) {
        dataRepresentation = key.dataRepresentation
        publicKey = key.publicKey.x963Representation
    }

    /// Asks for Face ID or the passcode when the person opens a computer.
    func open(reason: String) async throws {
        end()
        let endsBefore = endCount
        // Counts from before the question, so the time on the screen is not extra.
        let until = ContinuousClock.now + Self.maxOpenTime
        // From before the question too: a notice that comes during it must not get lost.
        // The lock notice can come after iOS suspends the app, so the move to the background also ends the use.
        // The Face ID question does not move the app to the background.
        observers = [
            UIApplication.didEnterBackgroundNotification,
            UIApplication.protectedDataWillBecomeUnavailableNotification,
        ].map { name in
            NotificationCenter.default.addObserver(forName: name, object: nil, queue: nil) { [weak self] _ in
                Task { await self?.end() }
            }
        }
        let context: LAContext
        do {
            context = try await Self.authenticate(reason: reason)
        } catch {
            if endCount == endsBefore { end() }
            throw error
        }
        // An `end` or another `open` during the question wins over its answer.
        guard endCount == endsBefore else {
            context.invalidate()
            throw SecureEnclaveKeyError.locked
        }
        opened = (context, until)
        timer = Task { [weak self] in
            try? await Task.sleep(until: until, clock: .continuous)
            if !Task.isCancelled { await self?.end() }
        }
    }

    /// Stops the use of the key until the next `open`.
    func end() {
        endCount += 1
        opened?.context.invalidate()
        opened = nil
        timer?.cancel()
        timer = nil
        for observer in observers { NotificationCenter.default.removeObserver(observer) }
        observers = []
    }

    /// Signs while the key is open.
    func signature(for data: Data) async throws -> Data {
        // With nothing open, `end` would also stop a question that is on the screen.
        guard let opened else { throw SecureEnclaveKeyError.locked }
        guard ContinuousClock.now < opened.until else {
            end()
            throw SecureEnclaveKeyError.locked
        }
        return try sign(data, context: opened.context)
    }

    /// Asks the person for this one signature, also while the key is open.
    func signatureAskingAgain(for data: Data, reason: String) async throws -> Data {
        let context = try await Self.authenticate(reason: reason)
        defer { context.invalidate() }
        return try sign(data, context: context)
    }

    private func sign(_ data: Data, context: LAContext) throws -> Data {
        let key = try SecureEnclave.P256.Signing.PrivateKey(
            dataRepresentation: dataRepresentation, authenticationContext: context)
        return try key.signature(for: data).rawRepresentation
    }

    private static func authenticate(reason: String) async throws -> sending LAContext {
        // Zero is the default. It must stay zero: another value would accept the last unlock of the phone.
        let context = LAContext()
        context.touchIDAuthenticationAllowableReuseDuration = 0
        let access = try accessControl(flags: [.privateKeyUsage, .userPresence])
        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, any Error>) in
            context.evaluateAccessControl(access, operation: .useKeySign, localizedReason: reason) { isAllowed, error in
                if isAllowed {
                    continuation.resume()
                } else {
                    continuation.resume(throwing: error ?? SecureEnclaveKeyError.locked)
                }
            }
        }
        return context
    }
}

private func accessControl(flags: SecAccessControlCreateFlags) throws -> SecAccessControl {
    guard let access = SecAccessControlCreateWithFlags(nil, kSecAttrAccessibleWhenUnlockedThisDeviceOnly, flags, nil)
    else { throw SecureEnclaveKeyError.noAccessControl }
    return access
}
