import Foundation
import Testing

@testable import Skynet
@testable import SkynetCore

/// The connection of a computer. The test gives the answer to each command.
private actor FakeNewChatRelay: ComputerNewChatRelay {
    private(set) var commands: [(type: RemoteCommandType, id: String, body: Data)] = []
    private var answers: [Result<String, RelayFailure>]
    private(set) var restarts = 0
    private let limits = AsyncStream<RemoteLimits>.makeStream()
    private let stateStream = AsyncStream<RelayState>.makeStream()

    init(_ answers: [Result<String, RelayFailure>]) { self.answers = answers }

    func send(_ command: RemoteCommand, timeout: Duration) async throws -> Data {
        commands.append((command.type, command.id, command.body))
        // The last answer stays.
        let answer = answers.count > 1 ? answers.removeFirst() : answers[0]
        return Data(try answer.get().utf8)
    }

    func follow(_ name: String, command: @escaping RelayClient.FollowCommand) async -> RelayClient.Updates {
        AsyncThrowingStream { $0.finish() }
    }

    func enterForeground() { restarts += 1 }
    func states() -> AsyncStream<RelayState> { stateStream.stream }
    func limitUpdates() -> AsyncStream<RemoteLimits> { limits.stream }
    func emit(_ state: RelayState) { stateStream.continuation.yield(state) }
    func emit(_ value: RemoteLimits) { limits.continuation.yield(value) }
    func endStates() { stateStream.continuation.finish() }
    func count() -> Int { commands.count }
    func ids() -> [String] { commands.map(\.id) }
    func types() -> [RemoteCommandType] { commands.map(\.type) }
    func bodyData(_ number: Int) throws -> Data {
        try JSONSerialization.data(
            withJSONObject: JSONSerialization.jsonObject(with: commands[number].body),
            options: [.sortedKeys, .withoutEscapingSlashes])
    }
}

@MainActor
struct ComputerNewChatRelayLinkTests {
    private let starts = ComputerNewChatStarts()
    private static let quick = ComputerNewChatRelayLink.Times(
        pause: .milliseconds(1), lifetime: .seconds(65), patience: .seconds(30))

    private func link(
        _ relay: FakeNewChatRelay, _ times: ComputerNewChatRelayLink.Times = quick
    ) -> ComputerNewChatRelayLink {
        ComputerNewChatRelayLink(client: relay, starts: starts, times: times)
    }

    private func request(_ target: ComputerNewChatRequest.Target = .folder("f1")) -> ComputerNewChatRequest {
        ComputerNewChatRequest(
            clientTurnID: "turn1", text: "Fix it", target: target, model: "codex/big", accountID: "a1",
            effort: "high", isFast: true, isPlanning: false, mode: .autoAcceptEdits, language: "he",
            timeZone: "Asia/Jerusalem")
    }

    private static let report = """
        {"computer":{"computer_id":"c1","name":"Studio","platform":"mac","app_version":"1","sandbox":"on"},
        "clis":[{"cli_id":"codex","name":"Codex","installed":true,"enabled":true,"signed_in":"yes","steer":true},
        {"cli_id":"claude","name":"Claude Code","installed":true,"enabled":false,"signed_in":"unknown","steer":true}],
        "models":[{"model":"m1","label":"Big","paid_by":"cli_plan","efforts":["low"],"fast":true,
        "permission_modes":["supervised","auto_accept_edits","later"],"plan_mode":true,"cli_id":"codex"},
        {"model":"m2","label":"Agent","paid_by":"skynet_credit","efforts":[],"fast":false,"permission_modes":[],
        "plan_mode":false},
        {"model":"m3","label":"Own","paid_by":"own_key","efforts":[],"fast":false,"permission_modes":[],
        "plan_mode":false,"key_id":"k1"},
        {"model":"m4","label":"Other","paid_by":"somebody","efforts":[],"fast":false,"permission_modes":[],
        "plan_mode":false}],
        "models_state":"STATE",
        "accounts":[{"account_id":"a1","cli_id":"codex","name":"Work","default":true,"paused":false,"quota":"ok"},
        {"account_id":"a2","cli_id":"codex","name":"Home","default":false,"paused":true,"quota":"used_up"},
        {"account_id":"a3","cli_id":"codex","name":"Old","default":false,"paused":false,"quota":"used_up",
        "paused_until":5000}],
        "saved_keys":[{"key_id":"k1","label":"OpenRouter","provider":"openrouter","last4":"1234","state":"refused"}],
        "repositories":[{"repository_id":"r1","name":"me/app","branches":["main"]}],
        "limits":{"all_chats":true,"folders":[{"folder_id":"f1","name":"Site"}],"highest_mode":"auto","groups":[],
        "session_approval":false}}
        """

    // MARK: Report

    @Test func theReportOfTheComputerBecomesTheChoices() async throws {
        let relay = FakeNewChatRelay([.success(Self.report.replacing("STATE", with: "ready"))])
        let report = try await link(relay).report()
        #expect(await relay.types() == [.newChatCapabilities])
        #expect(report.clis.map(\.isSignedIn) == [.yes, .unknown])
        #expect(report.clis.map(\.isEnabled) == [true, false])
        // A payer that this app does not know is not a choice.
        #expect(report.models.map(\.payer) == [.cli("codex"), .credit, .key("k1")])
        #expect(report.models[0].modes == [.supervised, .autoAcceptEdits])
        #expect(
            report.accounts.map(\.pause)
                == [nil, .byPerson, .limitReached(until: Date(timeIntervalSince1970: 5))])
        #expect(report.keys.map(\.works) == [.no])
        #expect(report.folders.map(\.name) == ["Site"])
        #expect(report.repositories.first?.defaultBranch == nil)
        #expect(report.highestMode == .auto && report.defaultMode == .supervised && report.hasAllModels)
    }

    @Test func aReportThatCannotBeReadIsAFailure() async {
        await #expect(throws: RelayFailure.badEvent) {
            try await link(FakeNewChatRelay([.success("{}")])).report()
        }
    }

    @Test(arguments: ["loading", "unknown"])
    func aReportWithoutItsModelsAsksForAnotherRead(_ state: String) async throws {
        let link = link(FakeNewChatRelay([.success(Self.report.replacing("STATE", with: state))]))
        var events = await link.events().makeAsyncIterator()
        #expect(try await link.report().hasAllModels == false)
        #expect(await events.next() == .reportChanged)
    }

    /// The reads by itself end, and a read that the person asks for starts them again.
    @Test func theReadsByItselfHaveALimit() async throws {
        let relay = FakeNewChatRelay([.success(Self.report.replacing("STATE", with: "loading"))])
        let link = link(relay)
        let events = await link.events()
        let reads = Task { for await event in events where event == .reportChanged { _ = try? await link.report() } }
        for round in 1...2 {
            _ = try await link.report()
            let most = round * 11
            for _ in 0..<500 where await relay.count() < most { try await Task.sleep(for: .milliseconds(10)) }
            try await Task.sleep(for: .milliseconds(100))
            #expect(await relay.count() == most)
        }
        reads.cancel()
    }

    @Test func aChangeOfTheLimitsAsksForAnotherRead() async throws {
        let relay = FakeNewChatRelay([.success("{}")])
        var events = await link(relay).events().makeAsyncIterator()
        await relay.emit(.connected)
        #expect(await events.next() == .state(.connected))
        await relay.emit(
            try JSONDecoder().decode(
                RemoteLimits.self,
                from: Data(
                    #"{"all_chats":true,"folders":[],"highest_mode":"auto","groups":[],"session_approval":false}"#
                        .utf8)))
        #expect(await events.next() == .reportChanged)
        await relay.endStates()
        #expect(await events.next() == nil)
    }

    // MARK: Start

    @Test func aStartInAFolderHasTheFieldsOfTheProtocol() async throws {
        let relay = FakeNewChatRelay([.success(#"{"chat_id":"chat1","turn_id":"t"}"#)])
        #expect(try await link(relay).start(request()) == "chat1")
        #expect(await relay.types() == [.newChatStart])
        let body = String(decoding: try await relay.bodyData(0), as: UTF8.self)
        #expect(
            body == """
                {"account_id":"a1","client_turn_id":"turn1","effort":"high","fast":true,"folder_id":"f1",\
                "language":"he","model":"codex/big","permission_mode":"auto_accept_edits","plan_mode":false,\
                "text":"Fix it","time_zone":"Asia/Jerusalem"}
                """)
    }

    @Test func aStartInARepositoryHasNoFolder() async throws {
        let relay = FakeNewChatRelay([.success(#"{"chat_id":"chat1","turn_id":"t"}"#)])
        _ = try await link(relay).start(request(.repository("r1", branch: "main")))
        let body = String(decoding: try await relay.bodyData(0), as: UTF8.self)
        #expect(body.contains(#""repository":{"branch":"main","repository_id":"r1"}"#))
        #expect(!body.contains("folder_id"))
    }

    @Test(arguments: [("result_unknown", ""), ("failed", "cancelled"), ("failed", "error")])
    func aStartWithAnUnknownResultIsALostAnswer(_ code: String, _ reason: String) async {
        let link = link(FakeNewChatRelay([.failure(.refused(code: code, reason: reason))]))
        await #expect(throws: RelayFailure.answerLost) { try await link.start(request()) }
    }

    /// The chat can exist, so this is no failure that lets the person send again.
    @Test func aStartWithAnAnswerThatCannotBeReadIsALostAnswer() async {
        let link = link(FakeNewChatRelay([.success("{}")]))
        await #expect(throws: RelayFailure.answerLost) { try await link.start(request()) }
    }

    // MARK: Lost answer

    /// Loses the answer of a start, then asks for the result over a new connection to the same computer.
    private func result(
        _ statuses: String..., times: ComputerNewChatRelayLink.Times = quick
    ) async throws -> (result: ComputerNewChatResult, relay: FakeNewChatRelay) {
        let relay = FakeNewChatRelay([.failure(.answerLost)] + statuses.map { .success($0) })
        await #expect(throws: RelayFailure.answerLost) { try await link(relay).start(request()) }
        let result = try await link(relay, times).result(of: "turn1")
        // The phone never sends the start again by itself.
        #expect(await relay.types().filter { $0 == .newChatStart }.count == 1)
        return (result, relay)
    }

    @Test func aCloneThatStillRunsIsAskedAgain() async throws {
        let (result, relay) = try await result(
            #"{"state":"running"}"#, #"{"state":"done","code":"ok","ids":{"chat_id":"chat1","turn_id":"t"}}"#)
        #expect(result == .started(chatID: "chat1"))
        #expect(await relay.types() == [.newChatStart, .commandStatus, .commandStatus])
        let start = await relay.ids()[0]
        #expect(String(decoding: try await relay.bodyData(1), as: UTF8.self) == #"{"command_id":"\#(start)"}"#)
    }

    @Test func aFailedCloneSaysWhy() async throws {
        let (result, _) = try await result(
            #"{"state":"done","code":"failed","reason":"repository_not_allowed"}"#)
        #expect(result == .refused(code: "repository_not_allowed"))
    }

    @Test(
        arguments: [
            #"{"state":"done","code":"result_unknown"}"#,
            #"{"state":"done","code":"failed","reason":"cancelled"}"#,
            #"{"state":"done","code":"failed","reason":"error"}"#,
        ])
    func aStopOfTheAppOnTheComputerLeavesItUnknown(_ status: String) async throws {
        #expect(try await result(status).result == .unknown)
    }

    private static let sureNo = #"{"state":"done","code":"failed","reason":"busy"}"#

    /// Loses the answer of a start, sends it again with the same id, and gets a sure "no" for the second one.
    private func resultOfTwoStarts(
        _ statuses: String..., times: ComputerNewChatRelayLink.Times = quick
    ) async throws -> (result: ComputerNewChatResult, asked: [String], starts: [String]) {
        let relay = FakeNewChatRelay(
            [.failure(.answerLost), .failure(.refused(code: "failed", reason: "busy"))]
                + statuses.map { .success($0) })
        let link = link(relay, times)
        await #expect(throws: RelayFailure.answerLost) { try await link.start(request()) }
        await #expect(throws: RelayFailure.refused(code: "failed", reason: "busy")) {
            try await link.start(request())
        }
        let result = try await link.result(of: "turn1")
        let asked = try await relay.commands.dropFirst(2).map {
            try JSONDecoder().decode([String: String].self, from: $0.body)["command_id"] ?? ""
        }
        return (result, asked, Array(await relay.ids().prefix(2)))
    }

    @Test func aRefusedSecondStartDoesNotHideTheChatOfTheFirst() async throws {
        let (result, asked, starts) = try await resultOfTwoStarts(
            #"{"state":"done","code":"ok","ids":{"chat_id":"chat1","turn_id":"t"}}"#, Self.sureNo)
        #expect(result == .started(chatID: "chat1"))
        #expect(asked == [starts[0]])
    }

    @Test func aRefusedSecondStartDoesNotMakeTheFirstOneSure() async throws {
        let (result, asked, starts) = try await resultOfTwoStarts(
            #"{"state":"done","code":"result_unknown"}"#, Self.sureNo)
        #expect(result == .unknown)
        #expect(asked == starts)
    }

    @Test func onlyASureNoForEachStartIsANo() async throws {
        let (result, asked, starts) = try await resultOfTwoStarts(
            #"{"state":"done","code":"failed","reason":"repository_not_allowed"}"#, Self.sureNo)
        #expect(result == .refused(code: "busy"))
        #expect(asked == starts)
    }

    @Test func aStartThatCannotArriveAnyMoreDidNotStart() async throws {
        let late = ComputerNewChatRelayLink.Times(
            pause: .milliseconds(1), lifetime: .zero, patience: .seconds(30))
        #expect(try await result(#"{"state":"not_known"}"#, times: late).result == .notStarted)
    }

    @Test func aStartThatCanStillArriveIsNotCalledLost() async throws {
        let short = ComputerNewChatRelayLink.Times(
            pause: .milliseconds(1), lifetime: .seconds(65), patience: .milliseconds(5))
        #expect(try await result(#"{"state":"not_known"}"#, times: short).result == .unknown)
    }

    @Test func aStartOfAnotherUseOfTheAppIsUnknown() async throws {
        let relay = FakeNewChatRelay([.success("{}")])
        #expect(try await link(relay).result(of: "other") == .unknown)
        #expect(await relay.count() == 0)
    }

    /// The computer says "not known" to the new pairing, also when the chat started for the old one.
    @Test func aNewPairingDoesNotAskForAStartOfTheOldOne() async throws {
        let world = World()
        world.store.saved = [World.studio]
        let computers = ComputersModel(services: world.services)
        try await world.unlock.unlock("c1")
        _ = computers.newChat(on: World.studio)
        let starts = try #require(world.connections.first?.newChatStarts)
        let old = ComputerNewChatRelayLink(
            client: FakeNewChatRelay([.failure(.answerLost)]), starts: starts, times: Self.quick)
        await #expect(throws: RelayFailure.answerLost) { try await old.start(request()) }
        computers.unfinishedStarts["c1"] = [
            .init(
                computerID: "c1", request: request(), payer: .cli("codex"), settings: .init(model: "codex/big"),
                target: .folder("f1"), canHaveOtherChoices: false)
        ]

        let add = computers.makeAddModel(replacing: "c1")
        add.typeCode()
        let pairing = Task { await add.submit("code") }
        world.pairing.allow(SavedComputer(id: "c1", name: "Studio", keys: Data([9])))
        await pairing.value
        let relay = FakeNewChatRelay([.success(#"{"state":"not_known"}"#)])
        let new = ComputerNewChatRelayLink(
            client: relay, starts: starts, times: .init(pause: .zero, lifetime: .zero, patience: .zero))
        #expect(try await new.result(of: "turn1") == .unknown)
        #expect(await relay.count() == 0)
    }

    // MARK: The connection of the computer

    @Test func theSheetUsesTheOneConnectionOfTheComputer() async throws {
        let world = World()
        world.store.saved = [World.studio]
        let computers = ComputersModel(services: world.services)
        #expect(computers.hasPairing)
        // No Face ID yet.
        #expect(computers.newChat(on: World.studio) == nil)
        try await world.services.unlock.unlock(World.studio.id)
        _ = computers.newChat(on: World.studio)
        let page = try #require(computers.current)
        #expect(page.access == .open)
        _ = computers.newChat(on: World.studio)
        #expect(computers.current === page)
        world.store.saved = []
        #expect(!computers.hasPairing)
    }

    /// Real keys and encryption, from the sheet to the chat that it started.
    @Test func aChatStartsOnAPairedComputer() async throws {
        let studio = try #require(ComputerFakeServer.make())
        let server = RemoteControlServer(requests: studio, streams: studio)
        let pairing = ServerComputerPairing(server: server, account: "person@example.com", maker: .software)
        _ = try await pairing.start(code: ComputerFakeServer.code)
        pairing.confirm(true)
        await studio.allow()
        let computer = try await pairing.waitForAllow()
        let services = ComputerServices.live(
            server: server, account: SessionAccount(id: "1", email: "person@example.com", name: "Person"),
            item: MemoryItem(), maker: .software)
        try services.store.save(computer)
        let computers = ComputersModel(services: services)
        let model = ComputerNewChatModel(computers: computers, hasConsent: true, language: "en") {
            computers.newChat(on: $0)
        }
        await model.start(on: computer.id)
        await eventually("The report arrives") { model.report != nil }
        model.choose(folder: "web")
        model.text = "Fix it"
        #expect(model.obstacle == nil)
        await model.send()
        #expect(model.started == .init(computerID: computer.id, chatID: "new"))
        let chat = ComputerChat(id: "new", title: "", mark: nil)
        #expect(computers.current?.makeChat(chat, hasConsent: true) != nil)
    }
}

private final class MemoryItem: TokenStore, @unchecked Sendable {
    var data: Data?
    func load() throws -> Data? { data }
    func save(_ data: Data) throws { self.data = data }
    func clear() throws { data = nil }
}
