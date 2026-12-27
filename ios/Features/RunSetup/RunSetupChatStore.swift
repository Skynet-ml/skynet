import Foundation
import Observation
import SkynetCore
import SkynetUI

/// The chat of one setup. It is a page of the Chat tab's own stores, so a turn that runs after the setup closed can
/// stop there.
///
/// `ChatComposer` sends the first message as it sends each other one. After a lost answer it looks for the message
/// in the person's chats, and it never starts a second turn without a tap.
@MainActor @Observable
final class RunSetupChatStore: RunSetupChat {
    private(set) var page: ChatPageStore?
    @ObservationIgnored private let pages: ChatPages

    init(pages: ChatPages) { self.pages = pages }

    func begin(_ brief: RunSetupBrief) async -> String? {
        let page = pages.newSetupChat()
        self.page = page
        page.composer.start()
        page.composer.setRepository(brief.pick.repository)
        page.composer.setBranch(brief.pick.branch)
        page.composer.setText(Self.message(brief))
        await page.composer.tap()
        return page.id
    }

    func leave() {
        guard let page else { return }
        page.composer.stop()
        pages.leaveSetupChat(page)
        self.page = nil
    }

    /// Shows a chat that already exists, such as the one of a copied run.
    func open(_ id: String) {
        if page?.id != id { page = pages.setupChat(id) }
    }

    /// The words of the form, so that the agent reads the same text as the person.
    static func message(_ brief: RunSetupBrief) -> String {
        func trimmed(_ text: String) -> String { text.trimmingCharacters(in: .whitespacesAndNewlines) }
        return [
            Localized.setup("goal.request"),
            "\(Localized.setup("goal.improve"))\n\(trimmed(brief.goal))",
            "\(Localized.setup("goal.measure"))\n\(trimmed(brief.measure))",
        ].joined(separator: "\n\n")
    }
}
