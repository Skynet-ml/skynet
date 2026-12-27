import Foundation
import Testing

@testable import SkynetCore

@MainActor
struct ChatSetupModelTests {
    let server = FakeTurnServer()
    let clock = FakeChatClock()

    private func model() -> ChatSetupModel {
        ChatSetupModel(
            client: ChatHistoryClient(host: URL(string: "https://api.example.com")!, sender: server), pace: clock.pace)
    }

    private func answer(_ path: String, _ json: String, status: Int = 200) {
        let body = try! JSONDecoder().decode(ChatJSON.self, from: Data(json.utf8))
        server.routes[path] = { _ in (status, body) }
    }

    @Test func theModelsAreTheOnesThatRunOnCredit() async throws {
        answer(
            "/models", #"""
                {"providers":[],"free":[{"value":"free/a","available":true}],"models":[
                {"value":"anthropic/claude-x","label":"x","display_name":"Claude X","provider":"anthropic","available":true,
                "supports_thinking":true,"reasoning_efforts":["none","low","high","weird"],"default_reasoning_effort":"high",
                "reasoning_default_enabled":true,"featured":true,"is_default":true},
                {"value":"openai/y","label":"Y","provider":"openai","available":true,"supports_thinking":true},
                {"value":"acme/z","label":"Z","provider":"acme","available":true,"reasoning_efforts":[]},
                {"value":"own::k","label":"K","available":true,"byok_provider":"own"},
                {"value":"acme/off","label":"Off","available":false}]}
                """#)
        let model = model()
        await model.loadModels()
        guard case let .ready(models) = model.state.models else {
            Issue.record("not loaded")
            return
        }
        #expect(models.map(\.id) == ["anthropic/claude-x", "openai/y", "acme/z"])
        #expect(models[0].name == "Claude X")
        #expect(models[0].isDefault && models[0].isFeatured)
        #expect(models.map(\.efforts) == [["none", "low", "high"], ["none", "low", "medium", "high", "xhigh"], []])
        #expect(models[0].defaultEffort == "high")
    }

    @Test(arguments: [
        ("connectors.not_connected", ChatSetupModel.Load<[ChatRepository]>.notConnected),
        ("connectors.expired", .expired), ("connectors.reconnect_required", .expired),
        ("connectors.rejected", .failed(.refused(status: 409, code: "connectors.rejected"))),
    ])
    func gitHubThatIsNotConnectedIsNoFailure(
        code: String, expected: ChatSetupModel.Load<[ChatRepository]>
    ) async {
        answer("/connectors/github/repos", #"{"code":"\#(code)"}"#, status: 409)
        let model = model()
        await model.loadRepositories()
        #expect(model.state.repositories == expected)
    }

    @Test func theAnswerOfAnOldSearchIsDropped() async {
        let gate = ChatGate()
        var count = 0
        server.routes["/connectors/github/repos"] = { _ in
            count += 1
            let name = "acme/\(count)"
            if count == 1 { await gate.pass() }
            return (200, .object(["repositories": .array([.object(["full_name": .string(name)])])]))
        }
        let model = model()
        let old = Task { await model.loadRepositories() }
        await chatEventually("first") { gate.isReached }
        let new = Task { await model.loadRepositories(search: "app") }
        await chatEventually("types") { clock.sleeps == [0.3] }
        clock.wake()
        await new.value
        gate.open()
        await old.value
        guard case let .ready(repositories) = model.state.repositories else {
            Issue.record("not loaded")
            return
        }
        #expect(repositories.map(\.id) == ["acme/2"])
    }

    /// The page closed in the middle of a search. That is no failure to show when it opens again.
    @Test func aCancelledSearchIsNoFailure() async {
        let model = model()
        let search = Task { await model.loadRepositories(search: "app") }
        await chatEventually("types") { clock.sleeps == [0.3] }
        search.cancel()
        clock.wake()
        await search.value
        #expect(model.state.repositories == .none)
    }

    @Test func branchesAndEnvironments() async {
        answer("/connectors/github/branches", #"{"default_branch":"main","branches":["main","dev"]}"#)
        answer(
            "/agent/environments",
            #"{"environments":[{"id":"e-1","name":"Default","is_default":true,"variables":"A=1"},{"id":"e-2","name":"B"}]}"#)
        let model = model()
        await model.loadBranches(of: "acme/app")
        #expect(model.state.branches == .ready(ChatBranches(standard: "main", names: ["main", "dev"])))
        #expect(model.state.branchesOf == "acme/app")
        await model.loadEnvironments()
        guard case let .ready(environments) = model.state.environments else {
            Issue.record("not loaded")
            return
        }
        #expect(environments.map(\.name) == ["Default", "B"])
        #expect(environments.map(\.isDefault) == [true, false])
        // The variables of an environment never stay in the app.
        #expect(!"\(model.state)".contains("A=1"))
    }

    @Test func aTypedRepositoryNeedsAnOwnerAndAName() {
        #expect(ChatRepository.typed(" acme/my.app_1 ") == "acme/my.app_1")
        for text in ["", "acme", "acme/", "/app", "a/b/c", "acme/my app", "https://github.com/acme/app"] {
            #expect(ChatRepository.typed(text) == nil)
        }
    }
}
