import Observation
import SkynetCore

/// The way from a tap on a push to a computer chat. It asks for Face ID through the computer, as a tap
/// in the list does, and sends no command.
@MainActor
@Observable
final class ComputerPushRoute {
    enum Screen: Equatable {
        case chat(ComputerPushTarget)
        /// The screen of the computer. It says why the chat is not open: no Face ID, or pair again.
        case computer(id: String)
        /// This phone has no pairing with the computer. `RelayFailure.removed` has the text.
        case notPaired
    }

    private let computers: ComputersModel
    private var target: ComputerPushTarget?
    private var chats: ComputerChatsModel?

    init(computers: ComputersModel) {
        self.computers = computers
    }

    /// The screen for the last tap. It moves from the computer to the chat when the person unlocks later.
    /// Nothing after a sign-out, a removal, or a tap on another computer in the list.
    var screen: Screen? {
        guard let target else { return nil }
        guard let chats else { return .notPaired }
        guard computers.current === chats else { return nil }
        return chats.access == .open && !chats.needsPairing ? .chat(target) : .computer(id: target.computerID)
    }

    /// Call it when the app has its screens and an account. The last tap wins.
    func open(_ target: ComputerPushTarget) async {
        self.target = target
        chats = computers.select(target.computerID)
        await chats?.open()
    }

    /// Call it when the person leaves the screen.
    func close() {
        target = nil
        chats = nil
    }
}
