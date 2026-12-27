#if canImport(LocalAuthentication)
import Foundation
import LocalAuthentication

/// Asks for Face ID, Touch ID or the passcode. The signer of the command key uses `context`,
/// so the key does not ask again until `lock` runs.
@MainActor
final class SystemComputerUnlock: ComputerKeyUnlocking {
    private(set) var context: LAContext?

    func unlock(_ computerID: String) async throws {
        let context = LAContext()
        guard context.canEvaluatePolicy(.deviceOwnerAuthentication, error: nil) else {
            throw UnlockFailure.noPasscode
        }
        self.context = context
        let reason = String(localized: "mobile.computers.unlock_reason")
        let isConfirmed = await withCheckedContinuation { continuation in
            context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason) { isConfirmed, _ in
                continuation.resume(returning: isConfirmed)
            }
        }
        guard isConfirmed else {
            context.invalidate()
            throw UnlockFailure.cancelled
        }
    }

    func lock() {
        context?.invalidate()
        context = nil
    }
}
#endif
