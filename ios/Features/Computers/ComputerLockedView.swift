#if canImport(SwiftUI)
import SwiftUI

/// "This computer is locked" in place of the content, with a button that asks again.
struct ComputerLockedView: View {
    let reason: UnlockFailure
    let unlock: @MainActor () async -> Void

    var body: some View {
        ContentUnavailableView {
            Label("mobile.computers.locked.title", systemImage: "lock")
        } description: {
            Text(LocalizedStringKey(reason.lockedTextKey))
        } actions: {
            Button("mobile.computers.locked.unlock") { Task { await unlock() } }
        }
    }
}
#endif

extension UnlockFailure {
    /// Why the content is closed.
    var lockedTextKey: String {
        self == .noPasscode ? "mobile.computers.locked.no_passcode" : "mobile.computers.locked.text"
    }
}
