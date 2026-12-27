import Foundation
import Testing

@testable import SkynetCore

#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// Tells the path and the query of each request, and gives it to the server.
private struct ProviderKeysURLs: ChatRequestSender {
    let server: FakeTurnServer
    let ask: @MainActor @Sendable (String) -> Void

    init(_ server: FakeTurnServer, _ ask: @escaping @MainActor @Sendable (String) -> Void) {
        (self.server, self.ask) = (server, ask)
    }

    func send(_ request: URLRequest) async throws -> (status: Int, body: Data) {
        await ask(request.url!.path + (request.url!.query.map { "?\($0)" } ?? ""))
        return try await server.send(request)
    }
}

/// The person's own keys in the model picker and in a cloud chat.
@MainActor
struct ProviderKeysChatTests {
    /// The keys as the app knows them now.
    private final class Saved {
        var keys: [ProviderKey]?
        /// How many turns the composer told as accepted.
        var accepted = 0
    }

    private let server = FakeTurnServer()
    private let clock = FakeChatClock()
    private let saved = Saved()

    nonisolated private static func key(
        _ id: String, _ provider: String = "openai", _ status: String = "verified", off: Bool = false
    ) -> ProviderKey {
        let saved = ProviderKeysServer.Saved(id: id, provider: provider, status: status, disabled: off)
        return try! JSONDecoder().decode(ProviderKey.self, from: Data(saved.json.utf8))
    }

    private static func model(_ value: String, _ provider: String?) -> ChatModelChoice? {
        ChatModelChoice(
            .object([
                "value": .string(value), "label": .string("Name"), "available": .bool(true),
                "byok_provider": provider.map(ChatJSON.string) ?? .null,
            ]), onKey: provider != nil)
    }

    private let onKey = ProviderKeysChatTests.model("openai/gpt-x", "openai")!

    private func composer(
        on other: FakeTurnServer? = nil, isNew: Bool = false
    ) async -> ChatComposer {
        let server = other ?? server
        let chat =
            isNew
            ? ChatModel(newChat: { server.source($0) }, pace: clock.pace)
            : ChatModel(source: server.source("c-1"), pace: clock.pace)
        if !isNew, server.rows.isEmpty { server.rows = FakeChatBackend.turns(1) }
        let composer = ChatComposer(
            chat: chat, client: server.client(), locale: { "en" }, timeZone: { "UTC" },
            keys: { [saved] in saved.keys })
        composer.onTurnAccepted = { [saved] in saved.accepted += 1 }
        composer.start()
        await chatEventually("loaded") { chat.state.phase == .ready }
        return composer
    }

    // MARK: Picker

    @Test func aModelOnAKeyHasTheFormOfTheDesktopApp() {
        #expect(onKey.id == "openai::openai/gpt-x")
        #expect(onKey.keyProvider == "openai" && onKey.keyName == "OpenAI")
        // The server names the key already for a custom endpoint.
        #expect(Self.model("custom::openai/own", "custom")?.id == "custom::openai/own")
        let onCredit = Self.model("openrouter/acme/large", nil)
        #expect(onCredit?.id == "openrouter/acme/large" && onCredit?.keyName == nil)
        #expect(ChatModelChoice(.object(["value": .string("a"), "available": .bool(true)]), onKey: true) == nil)
    }

    @Test func eachListHasTheModelsOfItsPayer() async {
        let rows = #"""
            {"models":[{"value":"openai/gpt-x","label":"X","available":true,"byok_provider":"openai"},
            {"value":"openai/off","label":"Off","available":false,"byok_provider":"openai"},
            {"value":"openrouter/acme/large","label":"Large","available":true}]}
            """#
        let body = try! JSONDecoder().decode(ChatJSON.self, from: Data(rows.utf8))
        var asked: [String] = []
        server.routes["/models"] = { _ in (200, body) }
        server.routes["/billing/byok/models"] = { _ in (200, body) }
        let sender = ProviderKeysURLs(server) { asked.append($0) }
        let model = ChatSetupModel(
            client: ChatHistoryClient(host: URL(string: "https://api.example.com")!, sender: sender), pace: clock.pace)
        await model.loadModels()
        await model.loadKeyModels()
        guard case let .ready(credit) = model.state.models, case let .ready(keyed) = model.state.keyModels else {
            Issue.record("not loaded")
            return
        }
        #expect(credit.map(\.id) == ["openrouter/acme/large"])
        #expect(keyed.map(\.id) == ["openai::openai/gpt-x"])
        // Without `chat`, the server leaves the models of a custom endpoint out.
        #expect(asked == ["/models", "/billing/byok/models?chat=true"])
    }

    /// The server refuses a longer pick, because it stores the pick with the answer.
    @Test(arguments: [(128, true), (129, false)]) func aPickHasTheLengthThatTheServerTakes(length: Int, isListed: Bool) {
        let name = "openai/" + String(repeating: "x", count: length - "openai::openai/".count)
        #expect((Self.model(name, "openai") != nil) == isListed)
        #expect(Self.model(name, nil) != nil)
    }

    @Test func theGroupFollowsTheKeys() {
        let models = [onKey, Self.model("gemini/b", "google")!]
        func groups(_ keys: [ProviderKey]) -> [String: [String]] {
            Dictionary(
                uniqueKeysWithValues: ProviderKeyGroup.groups(keys: keys, models: models).map {
                    ($0.id, $0.models.map(\.id))
                })
        }
        #expect(groups([]) == [:])
        #expect(groups([Self.key("a", off: true)]) == [:])
        #expect(groups([Self.key("a")]) == ["a": [onKey.id]])
        #expect(groups([Self.key("a", "openai", "invalid")]) == ["a": []])
        // The server uses the first key of a provider that is on, also when it does not work.
        #expect(
            groups([
                Self.key("off", off: true), Self.key("first"), Self.key("second"),
                Self.key("bad", "google", "invalid"), Self.key("later", "google"), Self.key("none", "groq"),
            ]) == ["first": [onKey.id], "bad": [], "none": []])
    }

    // MARK: Send

    @Test func aSendNamesTheKeyAndTheModel() async {
        let composer = await composer()
        saved.keys = [Self.key("a")]
        composer.setModel(onKey)
        composer.setText("Hello")
        #expect(composer.action == .send)
        await composer.tap()
        #expect(server.sends.map { $0["model"] } == [.string("openai::openai/gpt-x")])
        #expect(saved.accepted == 1)
        composer.stop()
    }

    @Test(arguments: [
        ([], .keyDeleted("OpenAI")),
        ([key("g", "google")], .keyDeleted("OpenAI")),
        ([key("a", off: true)], .keyIsOff("OpenAI")),
        ([key("a", "openai", "invalid")], .keyNotWorking("OpenAI")),
        ([key("a", "openai", "unverified"), key("b")], .keyNotWorking("OpenAI")),
    ] as [([ProviderKey], ChatComposer.Reason)])
    func aKeyThatCannotPaySendsNothing(keys: [ProviderKey], reason: ChatComposer.Reason) async {
        let composer = await composer()
        composer.setModel(onKey)
        saved.keys = keys
        // The person sees it before they write.
        #expect(composer.action == .none(reason))
        composer.setText("Hello")
        #expect(composer.action == .none(reason))
        #expect(reason.phrase?.argument == "OpenAI")
        await composer.tap()
        await composer.sendLastAgain()
        #expect(server.sends.isEmpty && server.charges == 0)
        #expect(composer.state.model == onKey)
        // Only the person moves the chat to credit.
        composer.setModel(nil)
        #expect(composer.action == .send)
        composer.stop()
    }

    @Test func aKeyThatWorksAgainNeedsNoNewPick() async {
        let composer = await composer()
        composer.setModel(onKey)
        composer.setText("Hello")
        saved.keys = [Self.key("a", "openai", "invalid")]
        #expect(composer.action == .none(.keyNotWorking("OpenAI")))
        saved.keys = [Self.key("a")]
        #expect(composer.action == .send)
        composer.stop()
    }

    /// Only the server's code says that a refusal is about the key. 409 is also a busy chat, newer messages or a full
    /// storage, and 422 is also a message of a wrong form.
    @Test(arguments: [
        (422, "models.unknown_model", .modelNotOnKey("OpenAI")),
        (400, "billing.byok_model_not_served", .modelNotOnKey("OpenAI")),
        (400, "billing.byok_missing_connection", .keyRefused("OpenAI")),
        (400, "billing.byok_invalid_endpoint", .keyRefused("OpenAI")),
        (409, "billing.byok_key_undecryptable", .keyRefused("OpenAI")),
        (502, "billing.byok_key_unverifiable", .keyRefused("OpenAI")),
        (503, "billing.byok_not_configured", .keyRefused("OpenAI")),
        (422, nil, .refused(.refused(status: 422, code: nil))),
        (409, nil, .refused(.refused(status: 409, code: nil))),
        (409, "x", .refused(.refused(status: 409, code: "x"))),
        (402, "billing.insufficient_funds", .emptyBalance),
        (403, nil, .refused(.refused(status: 403, code: nil))),
    ] as [(Int, String?, ChatComposer.Notice)])
    func aRefusedKeyKeepsThePickAndTheDraft(status: Int, code: String?, notice: ChatComposer.Notice) async {
        let composer = await composer()
        saved.keys = [Self.key("a")]
        composer.setModel(onKey)
        composer.setText("Hello")
        server.fault = .status(status, code: code)
        await composer.tap()
        #expect(composer.state.notice == notice)
        #expect(composer.state.model == onKey)
        #expect(composer.state.text == "Hello")
        #expect(server.sends.count == 1 && server.charges == 0)
        // No turn runs, so the person can change who pays.
        composer.setModel(nil)
        await composer.tap()
        #expect(server.sends.count == 2 && server.sends.last?["model"] == nil)
        #expect(server.charges == 1 && composer.state.text == "")
        composer.stop()
    }

    @Test func aRefusalOnCreditNamesNoKey() async {
        let composer = await composer()
        composer.setText("Hello")
        server.fault = .status(422)
        await composer.tap()
        #expect(composer.state.notice == .refused(.refused(status: 422, code: nil)))
        composer.stop()
    }

    @Test func aTurnThatFailsNamesItsKey() async {
        let composer = await composer()
        saved.keys = [Self.key("a")]
        composer.setModel(onKey)
        composer.setText("Hello")
        await composer.tap()
        // A new pick is for the next turn.
        composer.setModel(nil)
        server.emit("error", #"{"error":"Server text","code":"agent.own_key.failed","params":{"provider":"openai"}}"#)
        await chatEventually("failed") { composer.state.notice != nil }
        #expect(composer.state.notice == .keyTurnFailed("OpenAI"))
        #expect(composer.state.notice?.isAboutKey == true)
        #expect(server.sends.count == 1)
        composer.stop()
    }

    private static func holdMainActor() { Thread.sleep(forTimeInterval: 0.002) }

    /// The error can come before the send has its answer. That order is rare, so this looks at many turns.
    @Test func aTurnThatFailsAtOnceNamesItsKey() async {
        saved.keys = [Self.key("a")]
        var notices: [ChatComposer.Notice?] = []
        for _ in 0..<150 {
            let server = FakeTurnServer()
            server.rows = FakeChatBackend.turns(1)
            server.beforeStream = {
                server.emit("error", #"{"error":"Server text","code":"agent.own_key.failed"}"#)
                // The main actor is busy, so both events wait for it together.
                Task { Self.holdMainActor() }
            }
            let composer = await composer(on: server)
            composer.setModel(onKey)
            composer.setText("Hello")
            await composer.tap()
            await chatEventually("failed") { !composer.chat.state.isWorking }
            notices.append(composer.state.notice)
            composer.stop()
        }
        #expect(notices.filter { $0 != .keyTurnFailed("OpenAI") } == [])
    }

    @Test(arguments: ["billing.insufficient_funds", "capacity", "context_too_long", "provider_quota", "", "later"])
    func aFailureWithAnotherCauseDoesNotBlameTheKey(code: String) async {
        let composer = await composer()
        saved.keys = [Self.key("a")]
        composer.setModel(onKey)
        composer.setText("Hello")
        await composer.tap()
        server.emit("error", #"{"error":"Server text","code":"\#(code)"}"#)
        await chatEventually("failed") { !composer.chat.state.isWorking }
        #expect(composer.state.notice == nil)
        composer.stop()
    }

    @Test func aFailedTurnOnCreditNamesNoKey() async {
        let composer = await composer()
        saved.keys = [Self.key("a")]
        composer.setModel(onKey)
        composer.setText("Hello")
        await composer.tap()
        server.finish()
        await chatEventually("ended") { composer.chat.state.turnID == nil && !composer.chat.state.isWorking }
        composer.setModel(nil)
        composer.setText("Again")
        await composer.tap()
        server.emit("error", #"{"error":"Server text","code":"provider_quota"}"#)
        await chatEventually("failed") { !composer.chat.state.isWorking }
        #expect(server.sends.count == 2)
        #expect(composer.state.notice == nil)
        composer.stop()
    }

    /// An answer with a code says more than its status.
    @Test(arguments: [
        (409, "billing.byok_key_undecryptable", .keyRefused("OpenAI")),
        (400, "billing.byok_model_not_served", .modelNotOnKey("OpenAI")),
        (422, "models.unknown_model", .modelNotOnKey("OpenAI")),
        (409, "agent.schedule.running", nil), (400, "agent.other", nil), (422, "agent.other", nil),
        (400, nil, nil), (409, nil, nil), (422, nil, nil), (500, nil, nil),
    ] as [(Int, String?, ChatComposer.Notice?)])
    func onlyARefusalAboutTheKeyNamesIt(status: Int, code: String?, notice: ChatComposer.Notice?) {
        #expect(ChatComposer.Notice(refusal: .refused(status: status, code: code), key: "OpenAI") == notice)
        #expect(ChatComposer.Notice(refusal: .refused(status: status, code: code), key: nil) == nil)
    }

    // MARK: A lost message

    /// A chat whose message "Hello" on `model` got no answer, also not to its repeats.
    private func lost(
        _ model: ChatModelChoice?, _ fault: FakeTurnServer.Fault = .neverArrives, isNew: Bool = false
    ) async -> ChatComposer {
        saved.keys = [Self.key("a")]
        let composer = await composer(isNew: isNew)
        composer.setModel(model)
        composer.setText("Hello")
        (server.fault, server.faultStays) = (fault, true)
        await composer.tap()
        (server.fault, server.faultStays) = (nil, false)
        #expect(composer.state.notice == .notConfirmed)
        return composer
    }

    private var models: Set<String?> { Set(server.sends.map { $0.text("model") }) }

    @Test(arguments: [true, false]) func aRepeatKeepsItsOwnModel(isNew: Bool) async {
        let composer = await lost(onKey, isNew: isNew)
        composer.setModel(Self.model("openai/other", "openai"))
        await composer.tap()
        #expect(models == [onKey.id])
        #expect(server.ids("Hello").count == 1 && server.charges == 1)
        #expect(composer.state.text == "")
        composer.stop()
    }

    @Test(arguments: [(true, false), (true, true), (false, false), (false, true)])
    func aRepeatNeverChangesItsPayerInSilence(isOnKey: Bool, isNew: Bool) async {
        let (first, second) = isOnKey ? (onKey, nil) : (nil, onKey)
        let composer = await lost(first, isNew: isNew)
        let before = server.sends
        composer.setModel(second)
        await composer.tap()
        // Nothing went out, and the pick shows who pays for the repeat.
        #expect(server.sends == before)
        #expect(composer.state.notice == .keepsModel(first?.keyName))
        #expect(composer.state.model == first)
        #expect(composer.state.text == "Hello")
        #expect(saved.accepted == 0)
        await composer.tap()
        #expect(server.sends.count == before.count + 1)
        #expect(models == [first?.id])
        #expect(server.ids("Hello").count == 1 && server.charges == 1)
        #expect(saved.accepted == 1)
        composer.stop()
    }

    /// The server gives the turn of a message that arrived, also when its key does not work any more.
    @Test(arguments: [[], [key("a", "openai", "invalid")], [key("a", off: true)]] as [[ProviderKey]])
    func aRepeatFindsItsTurnAlsoWithABrokenKey(keys: [ProviderKey]) async {
        let composer = await lost(onKey, .losesReply, isNew: true)
        saved.keys = keys
        #expect(composer.action == .send)
        await composer.tap()
        #expect(composer.chat.state.conversationID == "c-1")
        #expect(models == [onKey.id])
        #expect(server.ids("Hello").count == 1 && server.charges == 1)
        #expect(saved.accepted == 1)
        #expect(composer.state.text == "")
        composer.stop()
    }

    /// Only the lost message can go on a broken key, because the server can have its turn.
    @Test func anotherTextDoesNotGoOnABrokenKey() async {
        let composer = await lost(onKey)
        saved.keys = []
        composer.setText("Hello again")
        #expect(composer.action == .none(.keyDeleted("OpenAI")))
        await composer.tap()
        #expect(server.ids("Hello again").isEmpty)
        composer.stop()
    }

    @Test func theSameWordsForAnotherRepositoryDoNotGoOnABrokenKey() async {
        let composer = await lost(onKey, isNew: true)
        saved.keys = []
        composer.setRepository("acme/app")
        #expect(composer.action == .none(.keyDeleted("OpenAI")))
        composer.setRepository(nil)
        #expect(composer.action == .send)
        composer.stop()
    }

    /// A refused key means that no turn ran. Then the person can move the message, and it keeps its id.
    @Test(arguments: [true, false]) func thePersonMovesARefusedRepeatToAnotherPayer(isKeyDeleted: Bool) async {
        let composer = await lost(onKey)
        if isKeyDeleted { saved.keys = [] }
        server.fault = .status(400, code: "billing.byok_missing_connection")
        await composer.tap()
        #expect(composer.state.notice == .keyRefused("OpenAI"))
        #expect(composer.state.model == onKey)
        #expect(composer.action == (isKeyDeleted ? .none(.keyDeleted("OpenAI")) : .send))
        #expect(saved.accepted == 0)
        composer.setModel(nil)
        await composer.tap()
        #expect(server.sends.last?["model"] == nil)
        #expect(server.ids("Hello").count == 1 && server.charges == 1)
        #expect(saved.accepted == 1)
        #expect(composer.state.text == "")
        composer.stop()
    }

    /// A repeat gets the turn from its first event, and here nobody saw its error before.
    @Test func aRepeatOfATurnThatFailedNamesItsKey() async {
        let composer = await lost(onKey, .losesReply)
        server.emit("error", #"{"error":"Server text","code":"agent.own_key.failed"}"#)
        await composer.tap()
        await chatEventually("failed") { composer.state.notice != nil }
        #expect(composer.state.notice == .keyTurnFailed("OpenAI"))
        #expect(server.charges == 1)
        composer.stop()
    }

    private func storeQuestion() {
        let question = #"""
            {"tool_calls":[{"id":"q-1","tool":"ask_user","status":"done","payload":{"result":
            {"questions":[{"question":"Which one?","options":[{"label":"A"},{"label":"B"}]}]}}}]}
            """#
        let fields = try! JSONDecoder().decode(ChatJSON.self, from: Data(question.utf8)).object!
        server.rows = FakeChatBackend.turns(1)
        server.rows.append(FakeChatBackend.message(3, "user", "Go on"))
        server.rows.append(FakeChatBackend.message(4, "assistant", "Please choose.", fields))
    }

    /// "Skip" of a question is a send too.
    @Test func skipObeysTheKey() async {
        storeQuestion()
        let composer = await composer()
        #expect(composer.state.question != nil)
        composer.setModel(onKey)
        saved.keys = []
        await composer.declineQuestion()
        #expect(server.sends.isEmpty)
        saved.keys = [Self.key("a")]
        await composer.declineQuestion()
        #expect(server.sends.map { $0["model"] } == [.string(onKey.id)])
        composer.stop()
    }

    /// A lost "Skip" keeps its payer too, and a broken key does not hold it for ever.
    @Test func aLostSkipKeepsItsPayer() async {
        storeQuestion()
        saved.keys = [Self.key("a")]
        let composer = await composer()
        composer.setModel(onKey)
        (server.fault, server.faultStays) = (.neverArrives, true)
        await composer.declineQuestion()
        (server.fault, server.faultStays) = (nil, false)
        #expect(composer.state.notice == .notConfirmed)
        let count = server.sends.count
        saved.keys = []
        composer.setModel(nil)
        await composer.declineQuestion()
        #expect(composer.state.notice == .keepsModel("OpenAI"))
        #expect(server.sends.count == count)
        server.fault = .status(400, code: "billing.byok_missing_connection")
        await composer.declineQuestion()
        #expect(composer.state.notice == .keyRefused("OpenAI"))
        #expect(models == [onKey.id])
        composer.setModel(nil)
        await composer.declineQuestion()
        #expect(server.sends.last?["model"] == nil)
        #expect(server.ids("User declined to answer questions").count == 1 && server.charges == 1)
        composer.stop()
    }

    /// The turn failed before the chat found it. Its row says so, and no notice comes for an old event.
    @Test func anOldErrorOfAKeyIsNoNews() async {
        let composer = await lost(onKey, .losesReply)
        server.emit("error", #"{"error":"Server text","code":"agent.own_key.failed"}"#)
        await composer.chat.refresh()
        let failed = ChatRow.Content.ending(.failed(code: "agent.own_key.failed"))
        await chatEventually("joined") { composer.chat.state.rows.contains { $0.content == failed } }
        #expect(composer.state.text == "")
        #expect(composer.state.notice == nil)
        composer.stop()
    }

    /// The chat finds the lost message by itself, and then its key fails.
    @Test func aFoundTurnThatFailsNamesItsKey() async {
        let composer = await lost(onKey, .losesReply)
        await composer.chat.refresh()
        await chatEventually("found") { composer.state.text == "" && composer.chat.state.turnID != nil }
        await chatSettle()
        server.emit("error", #"{"error":"Server text","code":"agent.own_key.failed"}"#)
        await chatEventually("failed") { composer.state.notice != nil }
        #expect(composer.state.notice == .keyTurnFailed("OpenAI"))
        #expect(saved.accepted == 1)
        composer.stop()
    }

    // MARK: Stored chat

    /// The stored chat as the server gives it. It names a pick on a key only to the person who sent that turn.
    private func serveOwnKey(_ pick: String?) {
        server.routes["/agent/conversations/c-1"] = { [server] _ in
            (200, .object([
                "id": .string("c-1"), "updated_at": .string("v\(server.rows.count)"), "messages": .array(server.rows),
                "turn_id": server.turnID.map(ChatJSON.string) ?? .null,
                "own_key_model": pick.map(ChatJSON.string) ?? .null,
            ]))
        }
    }

    private static func isOnKey(_ model: String) -> Bool { model.contains("::") }

    private func storedModel(_ model: String) {
        server.rows = FakeChatBackend.turns(1)
        server.rows.append(FakeChatBackend.message(3, "user", "Go on"))
        server.rows.append(FakeChatBackend.message(4, "assistant", "Done", ["model": .string(model)]))
        serveOwnKey(Self.isOnKey(model) ? model : nil)
    }

    /// The pick of another person names their key, and here it would use the key of this person.
    @Test func theKeyOfAnotherPersonIsNoPick() async {
        storedModel(onKey.id)
        serveOwnKey(nil)
        let composer = await composer()
        #expect(composer.state.model == nil)
        composer.stop()
    }

    @Test func aLiveAnswerOfAnotherPersonIsNoPick() async {
        let composer = await composer()
        server.startElsewhere("From the web")
        await composer.chat.refresh()
        #expect(composer.chat.state.turnID != nil)
        server.emit("done", .object(["assistant_message": .string("Done"), "model": .string(onKey.id)]))
        await chatEventually("done") { !composer.chat.state.isWorking }
        #expect(composer.state.model == nil)
        composer.stop()
    }

    @Test func aStoredChatOnAKeyOpensWithThatKey() async {
        storedModel("openai::openai/gpt-x")
        let composer = await composer()
        #expect(composer.state.model?.id == onKey.id)
        #expect(composer.state.model?.keyName == "OpenAI" && composer.state.model?.name == "gpt-x")
        saved.keys = []
        #expect(composer.action == .none(.keyDeleted("OpenAI")))
        // "Auto" is a pick too, and the stored model does not come back over it.
        composer.setModel(nil)
        await composer.chat.refresh()
        #expect(composer.state.model == nil)
        composer.stop()
    }

    @Test(arguments: ["openrouter/acme/large", "::a", "a::"])
    func aStoredChatOnCreditTakesNoKey(model: String) async {
        storedModel(model)
        let composer = await composer()
        #expect(composer.state.model == nil)
        composer.stop()
    }

    // MARK: A page that opens again

    private let onCredit = ProviderKeysChatTests.model("openrouter/acme/small", nil)!

    /// What `ChatPages` does when the page of a chat closes and opens again.
    private func reopened(_ old: ChatComposer) async -> ChatComposer {
        old.stop()
        let chat = ChatModel(source: server.source("c-1"), pace: clock.pace)
        let composer = ChatComposer(
            chat: chat, client: server.client(), locale: { "en" }, timeZone: { "UTC" },
            keys: { [saved] in saved.keys })
        if let pick = old.pick { composer.restore(pick) }
        composer.start()
        await chatEventually("loaded again") { chat.state.phase == .ready }
        return composer
    }

    /// Another device adds a turn to the stored chat.
    private func turnElsewhere(_ model: String, byAnotherPerson: Bool = false) {
        serveOwnKey(Self.isOnKey(model) && !byAnotherPerson ? model : nil)
        server.rows.append(FakeChatBackend.message(server.rows.count + 1, "user", "From the web"))
        server.rows.append(
            FakeChatBackend.message(server.rows.count + 1, "assistant", "Done", ["model": .string(model)]))
    }

    @Test(arguments: [true, false]) func aPickOfCreditHoldsAgainstTheStoredKey(isAuto: Bool) async {
        storedModel(onKey.id)
        var composer = await composer()
        #expect(composer.state.model?.id == onKey.id)
        composer.setModel(isAuto ? nil : onCredit)
        for _ in 0..<2 {
            composer = await reopened(composer)
            #expect(composer.state.model == (isAuto ? nil : onCredit))
        }
        composer.stop()
    }

    @Test func aPickOfAKeyHoldsAgainstStoredCredit() async {
        storedModel("openrouter/acme/large")
        var composer = await composer()
        composer.setModel(onKey)
        // The person did not send with this pick, so a turn of another device does not end it.
        turnElsewhere("openrouter/acme/large")
        composer = await reopened(composer)
        #expect(composer.state.model == onKey)
        composer.stop()
    }

    @Test func withoutAPickTheStoredModelCounts() async {
        storedModel(onKey.id)
        var composer = await composer()
        #expect(composer.pick == nil)
        turnElsewhere("openrouter/acme/large")
        composer = await reopened(composer)
        #expect(composer.state.model == nil)
        composer.stop()
    }

    /// The fake server stores a plain model id, so this also shows that the own turn of the pick does not end it.
    @Test(arguments: [true, false]) func afterASendANewerTurnOfAnotherDeviceCounts(isOnKey: Bool) async {
        saved.keys = [Self.key("a")]
        var composer = await composer()
        let mine = isOnKey ? onKey : onCredit
        composer.setModel(mine)
        composer.setText("Hello")
        await composer.tap()
        server.finish()
        await chatEventually("ended") { composer.chat.state.turnID == nil && !composer.chat.state.isWorking }
        composer = await reopened(composer)
        #expect(composer.state.model == mine)

        turnElsewhere(isOnKey ? "openrouter/acme/large" : onKey.id)
        composer = await reopened(composer)
        #expect(composer.state.model?.id == (isOnKey ? nil : onKey.id))
        #expect(composer.pick == nil)
        composer.stop()
    }

    /// Nobody but this person moves their chat from their key to credit.
    @Test func aTurnOnTheKeyOfAnotherPersonDoesNotEndThePick() async {
        saved.keys = [Self.key("a")]
        var composer = await composer()
        composer.setModel(onKey)
        composer.setText("Hello")
        await composer.tap()
        server.finish()
        await chatEventually("ended") { composer.chat.state.turnID == nil && !composer.chat.state.isWorking }
        turnElsewhere("google::gemini/b", byAnotherPerson: true)
        composer = await reopened(composer)
        #expect(composer.state.model == onKey)
        composer.stop()
    }

    @Test(arguments: [true, false]) func aRefusedSendKeepsThePick(isOnKey: Bool) async {
        saved.keys = [Self.key("a")]
        storedModel(isOnKey ? "openrouter/acme/large" : onKey.id)
        var composer = await composer()
        let mine = isOnKey ? onKey : nil
        composer.setModel(mine)
        composer.setText("Hello")
        server.fault = .status(422)
        await composer.tap()
        #expect(composer.state.model == mine)
        composer = await reopened(composer)
        #expect(composer.state.model == mine)
        composer.stop()
    }

    @Test func aPickDuringTheSendIsForTheNextMessage() async {
        saved.keys = [Self.key("a")]
        var composer = await composer()
        composer.setModel(onKey)
        composer.setText("Hello")
        server.beforeStream = { composer.setModel(nil) }
        await composer.tap()
        server.finish()
        await chatEventually("ended") { composer.chat.state.turnID == nil && !composer.chat.state.isWorking }
        turnElsewhere(onKey.id)
        composer = await reopened(composer)
        #expect(composer.state.model == nil)
        composer.stop()
    }

    @Test func eachTextIsInTheEnglishCatalog() throws {
        let root = (0..<7).reduce(URL(filePath: #filePath)) { url, _ in url.deletingLastPathComponent() }
        let texts = try JSONDecoder().decode(
            [String: String].self, from: Data(contentsOf: root.appending(path: "i18n/locales/ui/en.json")))
        let reasons: [ChatComposer.Reason] = [.keyDeleted("A"), .keyIsOff("A"), .keyNotWorking("A")]
        let notices: [ChatComposer.Notice] = [
            .keyRefused("A"), .modelNotOnKey("A"), .keyTurnFailed("A"), .keepsModel("A"),
        ]
        #expect(texts[ChatComposer.Notice.keepsModel(nil).phrase.key] != nil)
        for phrase in reasons.compactMap(\.phrase) + notices.map(\.phrase) {
            #expect(phrase.argument == "A")
            #expect(texts[phrase.key]?.contains("{provider}") == true, "\(phrase.key)")
        }
    }
}
