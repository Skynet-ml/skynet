import Foundation
import Testing
@testable import SkynetCore

@Suite struct ProviderKeyFormTests {
    @Test func aKeyNeverPrintsItself() {
        let form = providerKeysForm()
        var dumped = ""
        dump(form, to: &dumped)
        dump(form.secret, to: &dumped)
        let texts = [
            "\(form.secret)", String(describing: form), String(reflecting: form), String(reflecting: form.secret),
            String(describing: Optional(form.secret)), "\([form])", dumped,
        ]
        for text in texts { #expect(!text.contains("marker") && !text.contains("0001"), "\(text)") }
    }

    @Test func aSendTakesTheKeyOutOfTheField() {
        var form = providerKeysForm(label: "Work")
        let taken = form.take()
        #expect(taken?.secret.text == providerKeysMarker)
        #expect(form.secret.text.isEmpty)
        // The person needs the other fields for another try.
        #expect(form.provider?.id == "openai" && form.label == "Work")
        #expect(form.take() == nil)
    }

    @Test func theFieldIsEmptyAfterTheBackground() {
        var form = providerKeysForm()
        form.clearSecret()
        #expect(form.secret.text.isEmpty && !form.isComplete)
    }

    @Test func aKeyNeedsAProviderThatThePersonPicked() {
        var form = ProviderKeyForm()
        form.secret.text = providerKeysMarker
        #expect(form.provider == nil && !form.isComplete)
        #expect(form.take() == nil)
        #expect(form.secret.text == providerKeysMarker)
        #expect(!providerKeysForm(" \n").isComplete)
    }

    @Test func theRequestHoldsOnlyTheFieldsOfAPhone() throws {
        func body(_ form: ProviderKeyForm) throws -> [String: String] {
            let request = SessionRequest.addProviderKey(form)
            #expect(request.method == "POST" && request.path == "/billing/byok/keys")
            return try JSONDecoder().decode([String: String].self, from: try #require(request.body))
        }
        #expect(try body(providerKeysForm(" \(providerKeysMarker)\n", label: "  "))
            == ["provider": "openai", "secret": providerKeysMarker])
        #expect(try body(providerKeysForm(label: " Work ")) == [
            "provider": "openai", "secret": providerKeysMarker, "label": "Work",
        ])
    }

    @Test func aLabelStaysInTheLimitOfTheServer() {
        // The server counts code points, and this family has five.
        #expect(providerKeysForm(label: String(repeating: "👨‍👩‍👦", count: 40)).label.unicodeScalars.count == 120)
    }

    @Test func anIdStaysInItsPartOfThePath() {
        #expect(SessionRequest.testProviderKey("a/b?c").path == "/billing/byok/keys/a%2Fb%3Fc/verify")
        #expect(SessionRequest.deleteProviderKey("..").path == "/billing/byok/keys/%2E%2E")
    }

    /// The web list has a test against the server list, but only this one reads both.
    @Test func theProvidersAreThoseOfTheWebAndTheServer() throws {
        var root = URL(filePath: #filePath)
        for _ in 0..<7 { root.deleteLastPathComponent() }
        func read(_ path: String) throws -> Substring {
            try String(contentsOf: root.appending(path: path), encoding: .utf8)[...]
        }
        let web = try read("frontend/src/features/billing/lib/byok.ts")
            .matches(of: /slug: "([^"]+)",\s*label: "([^"]+)"/).map { [String($0.1), String($0.2)] }
        #expect(web == KeyProvider.all.map { [$0.id, $0.name] })
        let registry = try read("backend/core/provider_registry.py")
        let start = try #require(registry.firstRange(of: "BYOK_PROVIDER_SLUGS: "))
        let end = try #require(registry[start.upperBound...].firstRange(of: "\n)"))
        let server = registry[start.upperBound..<end.lowerBound]
            .matches(of: /\("([a-z]+)", "[a-z_]+"\)/).map { String($0.1) }
        #expect(server == KeyProvider.all.map(\.id))
    }
}
