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
    /// The tap was for the computer that was open before it.
    private var isSameComputer = false
    /// The push that opened the chat on the screen, and its computer. The first content uses it up.
    @ObservationIgnored private var opened: ComputerPushTarget?
    @ObservationIgnored private weak var openedComputer: ComputerChatsModel?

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
        let before = computers.current
        chats = computers.select(target.computerID)
        isSameComputer = chats != nil && chats === before
        await chats?.open()
    }

    /// The chat for the screen. A push has no title, so it comes from the list, or later from the computer.
    func chat(_ target: ComputerPushTarget) -> ComputerChat {
        chats?.chats?.first { $0.id == target.chatID } ?? ComputerChat(id: target.chatID, title: "", mark: nil)
    }

    /// The new pages of the Chat tab for `screen`. The chat of the push stays when it is on the screen,
    /// because a new page has no draft, no files and no typed answers. It also stays when the person
    /// cancels Face ID: each action in it asks again.
    func show(_ screen: Screen, over pages: [ChatTabPage]) -> [ChatTabPage] {
        if isSameComputer, let chats, case .computerChat(let shown) = pages.last {
            if shown.id == target?.chatID, !chats.needsPairing {
                close()
                return pages
            }
            chats.keepUnsent()
        }
        switch screen {
        case .chat(let target):
            defer { close() }
            opened = target
            openedComputer = chats
            return [.computer, .computerChat(chat(target))]
        case .computer:
            return [.computer]
        case .notPaired:
            close()
            // The push of an unknown computer changes nothing, but a removed one has no pages.
            return computers.current == nil && pages.contains(.computer) ? [] : pages
        }
    }

    /// What the push says about the first content of the chat that it opened. A push says it only once.
    func notice(
        for status: ComputerChatStatus, in chatID: String, of computer: ComputerChatsModel
    ) -> ComputerChatNotice? {
        guard let target = opened, target.chatID == chatID, computer === openedComputer else { return nil }
        opened = nil
        return target.notice(for: status)
    }

    /// Call it when the pages of the Chat tab change. A push does not outlive the page of its chat, but
    /// one that waits for the unlock stays until the person leaves the computer.
    func pagesChanged(_ pages: [ChatTabPage]) {
        if pages.isEmpty { close() }
        let isShown = pages.contains {
            if case .computerChat(let chat) = $0 { chat.id == opened?.chatID } else { false }
        }
        if !isShown { opened = nil }
    }

    /// Call it when the chat is on the screen, and when the person leaves before that.
    func close() {
        target = nil
        chats = nil
    }
}
