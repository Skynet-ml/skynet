import Foundation
import SkynetCore
import Testing
@testable import Skynet

/// The chat pages with the fake chat server of the development build. The smoke test uses the same one.
@MainActor @Suite struct ChatPagesTests {
    private let pages = ChatPages(host: URL(string: "https://api.example.com")!, connection: ChatFakeServer())

    private func eventually(_ condition: () -> Bool) async throws {
        for _ in 0..<500 where !condition() { try await Task.sleep(for: .milliseconds(10)) }
        #expect(condition())
    }

    @Test func aPersonSendsAMessageAndApprovesACommand() async throws {
        let page = pages.newChat()
        page.composer.start()
        #expect(page.read(\.isNewChat))
        page.composer.setText("Say hello")
        #expect(page.read(\.action) == .send)
        await page.composer.tap()
        try await eventually { !page.input.state.approvals.isEmpty }
        let card = try #require(page.input.state.approvals.first)
        #expect(card.text == ChatFakeServer.command)
        #expect(card.choices == [.once, .forChat, .decline])
        #expect(page.id == "chat")

        await page.composer.choose(.once, approval: card.id)
        try await eventually { page.chat.page.turnID == nil && !page.chat.page.isWorking }
        #expect(page.input.state.approvals.isEmpty)
        #expect(page.input.state.text == "")
        #expect(page.composer.chat.state.rows.contains { $0.content == .answer(ChatFakeServer.answer) })
        #expect(!page.chat.isEmpty)
        page.composer.stop()
    }

    @Test func aDraftStaysWhenItsPageCloses() {
        let first = pages.newChat()
        first.composer.setText("Not sent yet")
        #expect(pages.chat("c-1") !== first)
        #expect(pages.newChat() === first)
        first.composer.setText("")
        let second = pages.newChat()
        #expect(second !== first)
        second.composer.setRepository("acme/app")
        #expect(pages.newChat() === second)
    }

    /// After a sign-out, nothing may keep the drafts and the connection of the old session.
    @Test func aDraftDoesNotKeepItsPages() {
        weak var kept: ChatPages?
        do {
            let pages = ChatPages(host: URL(string: "https://api.example.com")!, connection: ChatFakeServer())
            pages.newChat().composer.setText("Not sent yet")
            kept = pages
        }
        #expect(kept == nil)
    }

    @Test func anOpenChatWithNoWorkIsLoadedAgain() {
        let first = pages.chat("c-1")
        #expect(first.id == "c-1")
        #expect(pages.chat("c-1") !== first)
    }
}
