import Foundation
import SkynetCore
import Testing
@testable import Skynet

/// A pick on the person's own key, while chat pages open and close.
@MainActor @Suite struct ProviderKeyChatPagesTests {
    private struct Server: ChatRequestSender, EventStreamConnection {
        func send(_ request: URLRequest) async throws -> (status: Int, body: Data) {
            guard request.url?.path == "/billing/byok/models" else { return (404, Data()) }
            let row = #"{"value": "openai/gpt-x", "label": "X", "available": true, "byok_provider": "openai"}"#
            return (200, Data(#"{"models": [\#(row)]}"#.utf8))
        }

        func open(_ request: URLRequest) async throws -> EventStream { throw URLError(.notConnectedToInternet) }
    }

    @Test func aChatOnAKeyOpensAgainWithThatKey() async throws {
        let pages = ChatPages(host: URL(string: "https://api.example.com")!, connection: Server())
        let first = pages.chat("c-1")
        await first.setup.model.loadKeyModels()
        guard case .ready(let models) = first.setup.state.keyModels, let model = models.first else {
            Issue.record("not loaded")
            return
        }
        #expect(model.id == "openai::openai/gpt-x")
        first.composer.setModel(model)
        #expect(pages.chat("c-2").input.state.model == nil)
        let second = pages.chat("c-1")
        #expect(second !== first)
        #expect(second.input.state.model == model)
        // "Auto" is a pick too, so the stored model of the chat cannot take its place.
        second.composer.setModel(nil)
        let third = pages.chat("c-1")
        #expect(third.input.state.model == nil)
        #expect(third.composer.pick == second.composer.pick)
        #expect(third.composer.pick != nil)
    }
}
