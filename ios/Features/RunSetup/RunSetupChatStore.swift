import Foundation
import Observation
import SkynetCore
import SkynetUI

/// The chat of one setup. It has its own chat stores, and they go with the setup.
///
/// `ChatComposer` sends the first message as it sends each other one. After a lost answer it looks for the message
/// in the person's chats, and it never starts a second turn without a tap.
@MainActor @Observable
final class RunSetupChatStore: RunSetupChat {
    private(set) var page: ChatPageStore?
    @ObservationIgnored private let makePages: () -> ChatPages
    @ObservationIgnored private var pages: ChatPages

    init(makePages: @escaping () -> ChatPages) {
        self.makePages = makePages
        pages = makePages()
    }

    func begin(_ brief: RunSetupBrief) async -> String? {
        let page = pages.newChat()
        self.page = page
        page.composer.start()
        page.composer.setRepository(brief.pick.repository)
        page.composer.setBranch(brief.pick.branch)
        page.composer.setText(Self.message(brief))
        await page.composer.tap()
        return page.id
    }

    func leave() {
        page?.composer.stop()
        page = nil
        // The old stores keep a message that got no answer, and a new chat must not start with it.
        pages = makePages()
    }

    /// Shows a chat that already exists, such as the one of a copied run.
    func open(_ id: String) {
        if page?.id != id { page = pages.chat(id) }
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
