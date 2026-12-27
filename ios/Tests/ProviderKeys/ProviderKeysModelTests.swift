import Foundation
import SkynetCore
import Testing
@testable import Skynet

private let marker = "sk-test-marker-only-0001"
private let path = "/billing/byok/keys"

/// `ProviderKeysFlowTests` in SkynetCore has the tests of each decision. These run them inside the app.
@MainActor @Suite struct ProviderKeysModelTests {
    private let launch = Launch()

    private func signedIn(_ body: (ProviderKeysModel) async throws -> Void) async throws {
        try await launch.run {
            try await launch.signIn()
            await launch.server.set(path, 200, #"{"keys": [\#(Self.key("k1", "verified"))]}"#)
            try await body(ProviderKeysModel(client: launch.model.signedIn!.client))
        }
    }

    private static func key(_ id: String, _ status: String) -> String {
        """
        {"id": "\(id)", "provider": "openai", "label": null, "last4": "0001", "api_base": null,
         "status": "\(status)", "added_at": "2026-12-27T00:00:00+00:00", "disabled": false}
        """
    }

    private func filledForm() -> ProviderKeyForm {
        var form = ProviderKeyForm()
        form.provider = KeyProvider.all.first
        form.secret.text = marker
        return form
    }

    @Test func theModelShowsTheKeysOfTheFlow() async throws {
        try await signedIn { model in
            #expect(model.state.keys == nil)
            await model.flow.load()
            #expect(model.state.keys?.map(\.state) == [.works])
            await launch.server.set("\(path)/k1/verify", 200, Self.key("k1", "invalid"))
            await model.flow.test("k1")
            #expect(model.state.keys?.first?.state.textKey == "mobile.provider_keys.state.failed")
        }
    }

    @Test func aLostAnswerSendsTheKeyOnceAndEmptiesTheField() async throws {
        try await signedIn { model in
            await model.flow.load()
            await launch.server.drop(path)
            var form = filledForm()
            // The macro reads its argument as a constant, and `take` changes the form.
            let taken = form.take()
            let filled = try #require(taken)
            #expect(form.secret.text.isEmpty)
            #expect(await model.flow.add(filled))
            #expect(model.state.notice == .addIsUnknown)
            // The first list, the add and the new list.
            #expect(await launch.server.paths.filter { $0 == path }.count == 3)
            var dumped = ""
            dump(model.state, to: &dumped)
            dump(form, to: &dumped)
            #expect(!dumped.contains(marker))
        }
    }

    @Test func aSignOutLeavesNoWayToSendTheKey() async throws {
        try await signedIn { model in
            #expect(await launch.model.signOut())
            try await launch.wait { launch.model.screen == .signIn }
            #expect(await model.flow.add(filledForm()) == false)
            #expect(await !launch.server.paths.contains(path))
        }
    }

    @Test func aCrashReportHoldsNoKey() throws {
        let sent = CrashReporter.filteredSample(text: marker)
        let json = String(decoding: try JSONSerialization.data(withJSONObject: sent), as: UTF8.self)
        #expect(!json.contains(marker))
    }
}
