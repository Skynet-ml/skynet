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

    @Test func theFirstSendAsksForTheConsent() async throws {
        let server = ConsentServer()
        await server.set(ConsentServer.read, ConsentServer.state(false))
        await server.set(ConsentServer.accept, ConsentServer.state(true))
        let model = AIConsentModel(client: try await server.signedInClient())
        let pages = ChatPages(
            host: URL(string: "https://api.example.com")!, connection: ChatFakeServer(), consent: model)
        let page = pages.newChat()
        let prompt = try #require(page.consent)
        page.composer.start()
        page.composer.setText("Say hello")

        let refused = Task { await page.composer.tap() }
        try await eventually { prompt.isPresented }
        prompt.notNow()
        await refused.value
        #expect(page.input.state.text == "Say hello")
        #expect(page.read(\.isNewChat))

        let allowed = Task { await page.composer.tap() }
        try await eventually { prompt.isPresented }
        await prompt.allow()
        await allowed.value
        #expect(!prompt.isPresented)
        try await eventually { !page.input.state.approvals.isEmpty }
        // Another page of the same session does not ask again.
        #expect(pages.chat("c-1").consent?.model === model)
        #expect(await server.calls.filter { $0 == ConsentServer.accept }.count == 1)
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

    @Test func onlyThePagesOfAComputerCloseWithIt() {
        var path = ChatPath()
        path.showComputer()
        #expect(path.pages.count == 1)
        path.pages.append(.computerChat(ComputerChat(id: "a", title: "", mark: nil)))
        path.computerClosed()
        #expect(path.pages.isEmpty)
        path.showComputer()
        path.show(pages.newChat())
        path.computerClosed()
        #expect(path.pages.count == 1)
    }

    @Test func anOpenChatWithNoWorkIsLoadedAgain() {
        let first = pages.chat("c-1")
        #expect(first.id == "c-1")
        #expect(pages.chat("c-1") !== first)
    }
}
