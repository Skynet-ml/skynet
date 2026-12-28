import SkynetCore
#if canImport(SwiftUI)
import SwiftUI
#endif

/// The terminal panel of a chat.
final class ComputerTerminalEntry: ComputerPanelEntry {
    let terminals: ComputerTerminals
    private let context: ComputerPanelContext

    init(context: ComputerPanelContext) {
        self.context = context
        terminals = ComputerTerminals(
            computer: context.computer, relay: context.relay, unlock: context.unlock,
            policy: { context.policy }, connection: { context.connection })
        terminals.limitsChanged(context.policy, firstFolderID: context.folderID)
    }

    /// Loads the list again after a lost connection. It never asks for Face ID.
    func contextChanged() {
        terminals.limitsChanged(context.policy, firstFolderID: context.folderID)
        guard terminals.problem == .notSent, context.connection == .connected,
            context.unlock.isOpen(context.computer.id)
        else { return }
        Task { [terminals] in await terminals.load() }
    }

    #if canImport(SwiftUI) && canImport(UIKit)
    var view: AnyView { AnyView(ComputerTerminalPanel(terminals: terminals)) }
    #endif
}
