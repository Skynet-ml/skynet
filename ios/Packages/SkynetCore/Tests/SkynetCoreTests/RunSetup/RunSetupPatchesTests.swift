import Foundation
import Testing

@testable import SkynetCore

/// The chat of a setup, as `ChatModel` shows it live and after a load.
@MainActor
final class FakeSetupTurns {
    private var messages: [ChatMessage] = []
    private var running = false
    let server: FakeDraftServer

    init(_ server: FakeDraftServer) { self.server = server }

    func begin() {
        server.now += 1
        var message = ChatMessage(role: .user, text: "Go on", id: messages.count + 1)
        message.createdAt = server.now
        messages += [message, ChatMessage(role: .assistant, text: "")]
        running = true
        server.now += 1
    }

    /// A tool of the agent ends.
    func write(_ id: String, _ fields: [String: Any], status: String = "done") {
        let json: [String: Any] = [
            "id": id, "tool": "update_wizard_state", "status": status, "payload": ["result": ["wizard_state": fields]],
        ]
        let data = try! JSONSerialization.data(withJSONObject: json)
        var call = ChatFields(try! JSONDecoder().decode([String: ChatJSON].self, from: data))
        messages[messages.count - 1].tools.append(ChatToolCall(stored: &call)!)
        server.now += 1
    }

    func end() {
        messages[messages.count - 1].id = messages.count
        running = false
    }

    /// - Parameter last: Only the newest messages, as a load gives them.
    func state(last: Int? = nil) -> ChatModel.State {
        let shown = Array(messages.suffix(last ?? messages.count))
        var builder = ChatRowBuilder()
        builder.runningSince = running ? server.now : nil
        var state = ChatModel.State()
        state.phase = .ready
        state.conversationID = "chat-1"
        state.isWorking = running
        state.earlierRows = builder.rows(shown, keys: ChatKeys().keys(shown), isNewest: true)
        return state
    }
}

@MainActor
struct RunSetupPatchesTests {
    let server = FakeDraftServer()
    let clock = SetupClock()
    let chat: FakeSetupTurns
    let store = RunSetupStore(defaults: UserDefaults(suiteName: UUID().uuidString)!, account: "Dana")

    init() { chat = FakeSetupTurns(server) }

    /// The phone, or the phone after the app started again.
    private func phone() -> RunSetupPatches {
        let patches = RunSetupPatches(
            conversationID: "chat-1", connection: server, store: store, pace: clock.pace, now: { [server] in server.now })
        patches.open()
        return patches
    }

    /// Shows the chat of now, and waits until the phone has no more work.
    private func show(_ phone: RunSetupPatches, last: Int? = nil) async {
        phone.follow(chat.state(last: last))
        await settle(phone)
    }

    private func settle(_ phone: RunSetupPatches) async {
        await setupEventually("the phone is done") { !phone.isBusy || clock.isWaiting }
    }

    /// A phone that saw the first turn, which wrote the repository and the engine.
    private func afterFirstTurn() async -> RunSetupPatches {
        let phone = phone()
        chat.begin()
        await show(phone)
        chat.write("call-1", ["repository": "example/site", "optimizer_choice": "gepa"])
        await show(phone)
        chat.end()
        await show(phone)
        return phone
    }

    @Test func theFirstTurnMakesTheSetup() async {
        let phone = phone()
        chat.begin()
        await show(phone)
        #expect(!phone.state.isDone)
        chat.write("call-1", ["repository": "example/site"])
        await show(phone)
        // It is saved while the turn goes on, but more can come.
        #expect(server.repository == "example/site")
        #expect(phone.state.status == .saved)
        #expect(!phone.state.isDone)
        chat.write("call-2", ["optimizer_choice": "gepa", "repo_branch": "dev"])
        chat.end()
        await show(phone)
        #expect(server["optimizer", "choice"] as? String == "gepa")
        #expect(phone.state.isDone)
        #expect(server.saves.count == 2)
    }

    /// The agent knows the repository from the chat, so it writes only the other parts.
    @Test(arguments: [false, true]) func theFirstSetupHasThePickedRepository(appRestarts: Bool) async {
        var phone = RunSetupPatches(
            conversationID: "chat-1", pick: .init(repository: "example/site", branch: "dev"), connection: server,
            store: store, pace: clock.pace)
        phone.open()
        chat.begin()
        await show(phone)
        #expect(server.state == nil)
        if appRestarts { phone = self.phone() }
        chat.write("call-1", ["job_name": "Site"])
        chat.end()
        await show(phone)
        let repo = server["task", "repo"] as? [String: Any]
        #expect(repo?["repository"] as? String == "example/site")
        #expect(repo?["branch"] as? String == "dev")
        #expect(server["meta", "name"] as? String == "Site")
    }

    @Test func aCallThatStillRunsOrHasNoPatchChangesNothing() async {
        let phone = phone()
        chat.begin()
        chat.write("call-1", [:])
        await show(phone)
        chat.end()
        await show(phone)
        #expect(server.saves.isEmpty)
        #expect(phone.state.isDone)
    }

    @Test func aResultGoesInOnlyOneTime() async {
        var phone = await afterFirstTurn()
        server.web { $0.apply(.init(id: "", turnBegan: nil, fields: ["optimizer_choice": .string("auto")])) }
        // The rejoined stream and a load give the same calls again.
        await show(phone)
        // So does the stored chat after a new start of the app.
        phone = self.phone()
        await show(phone)
        #expect(server["optimizer", "choice"] as? String == "auto")
        #expect(server.saves.count == 1)
        #expect(phone.state.isDone)
    }

    @Test(arguments: [false, true]) func aTurnThatEndedInTheBackgroundGoesIn(appRestarts: Bool) async {
        var phone = await afterFirstTurn()
        chat.begin()
        await show(phone)
        phone.close()
        chat.write("call-2", ["optimizer_choice": "best_of_n"])
        chat.write("call-3", ["task_objective": "Faster"])
        chat.end()
        // Another device changed another part, and its page is closed now.
        server.web { $0.apply(.init(id: "", turnBegan: nil, fields: ["job_name": .string("Site")])) }
        server.webLeaves()
        if appRestarts { phone = self.phone() } else { phone.open() }
        await show(phone)
        #expect(server["optimizer", "choice"] as? String == "best_of_n")
        #expect(server["task", "objective"] as? String == "Faster")
        #expect(server["meta", "name"] as? String == "Site")
        #expect(phone.state.isDone)
        #expect(!phone.state.otherDeviceWon)
        #expect(server.saves.count == 2)
    }

    // MARK: The web page of the same chat was open

    /// The turn runs while the phone is in the background. The web page puts the change into the setup.
    private func webTook(
        _ fields: [String: Any], then change: [String: ChatJSON], last: Int? = nil
    ) async -> RunSetupPatches {
        let phone = await afterFirstTurn()
        chat.begin()
        await show(phone)
        phone.close()
        chat.write("call-2", fields)
        chat.end()
        let patch = try! JSONDecoder().decode(
            [String: ChatJSON].self, from: JSONSerialization.data(withJSONObject: fields))
        server.web { $0.apply(.init(id: "", turnBegan: nil, fields: patch)) }
        if !change.isEmpty { server.web { $0.apply(.init(id: "", turnBegan: nil, fields: change)) } }
        server.webLeaves()
        phone.open()
        await show(phone)
        return phone
    }

    @Test func aChangeThatTheWebPageTookIsNotSavedAgain() async {
        let phone = await webTook(["optimizer_choice": "best_of_n"], then: [:])
        #expect(phone.state.isDone)
        #expect(server.saves.count == 1)
        #expect(!phone.state.otherDeviceWon)
    }

    @Test func aLaterChangeOfThePersonStays() async {
        let phone = await webTook(
            ["optimizer_choice": "best_of_n", "job_name": "Site"], then: ["optimizer_choice": .string("autoresearch")])
        #expect(server["optimizer", "choice"] as? String == "autoresearch")
        #expect(server["meta", "name"] as? String == "Site")
        #expect(server.saves.count == 1)
        #expect(!phone.state.otherDeviceWon)
    }

    @Test func aChangeThatThePersonTookBackDoesNotReturn() async {
        // The web page took both fields, and the other one shows it.
        _ = await webTook(
            ["optimizer_choice": "best_of_n", "job_name": "Site"], then: ["optimizer_choice": .string("gepa")])
        #expect(server["optimizer", "choice"] as? String == "gepa")
        // The whole setup is as before the turn.
        #expect(server.saves.count == 1)
    }

    @Test func aSetupThatIsAsBeforeTheTurnDoesNotChange() async {
        _ = await webTook(["optimizer_choice": "best_of_n"], then: ["optimizer_choice": .string("gepa")])
        #expect(server["optimizer", "choice"] as? String == "gepa")
        #expect(server.saves.count == 1)
    }

    @Test func anotherValueOfThePersonWinsAndThePhoneSaysSo() async {
        let phone = await afterFirstTurn()
        chat.begin()
        await show(phone)
        phone.close()
        chat.write("call-2", ["optimizer_choice": "best_of_n", "task_objective": "Faster"])
        chat.end()
        // The page opened after the turn, so it never took the change.
        server.web { $0.apply(.init(id: "", turnBegan: nil, fields: ["optimizer_choice": .string("auto")])) }
        server.webLeaves()
        phone.open()
        await show(phone)
        #expect(server["optimizer", "choice"] as? String == "auto")
        #expect(server["task", "objective"] as? String == "Faster")
        #expect(phone.state.otherDeviceWon)
        phone.dismissNotes()
        #expect(!self.phone().state.otherDeviceWon)
    }

    @Test func filesForAnotherRepositoryStayOut() async {
        let phone = await afterFirstTurn()
        chat.begin()
        await show(phone)
        phone.close()
        chat.write("call-2", ["workspace_files": ["src/a.py": "a"], "workspace_base": "0123abc", "job_name": "Site"])
        chat.end()
        server.web { $0.apply(.init(id: "", turnBegan: nil, fields: ["repository": .string("example/other")])) }
        server.webLeaves()
        phone.open()
        await show(phone)
        #expect((server["workspace", "files"] as? [String: String]) == [:])
        #expect(server["workspace", "filesBase"] == nil)
        #expect(server["meta", "name"] as? String == "Site")
        #expect(phone.state.otherDeviceWon)
    }

    @Test func aChangeFromBeforeTheTurnGivesWayToTheAgent() async {
        let phone = await afterFirstTurn()
        // On the web or on the phone's own review.
        server.web { $0.apply(.init(id: "", turnBegan: nil, fields: ["optimizer_choice": .string("auto")])) }
        server.webLeaves()
        chat.begin()
        await show(phone)
        chat.write("call-2", ["optimizer_choice": "best_of_n"])
        chat.end()
        await show(phone)
        #expect(server["optimizer", "choice"] as? String == "best_of_n")
        #expect(!phone.state.otherDeviceWon)
    }

    // MARK: Two devices at one time

    @Test func aSaveOfAnotherDeviceInBetweenIsNotLost() async {
        let phone = await afterFirstTurn()
        chat.begin()
        await show(phone)
        chat.write("call-2", ["optimizer_choice": "best_of_n"])
        server.beforeSave = { [server] in
            var setup = RunSetupState(server.state!)
            setup.apply(.init(id: "", turnBegan: nil, fields: ["job_name": .string("Site")]))
            server.store(setup.json)
        }
        await show(phone)
        #expect(server["optimizer", "choice"] as? String == "best_of_n")
        #expect(server["meta", "name"] as? String == "Site")
        #expect(server.saves.count == 3)
        #expect(phone.state.status == .saved)
    }

    @Test func thePhoneWaitsForTheOpenWebPage() async {
        let phone = await afterFirstTurn()
        chat.begin()
        await show(phone)
        server.now += 31
        // The page changes another part first, so the change of the agent is not there yet.
        server.web { $0.apply(.init(id: "", turnBegan: nil, fields: ["job_name": .string("Site")])) }
        chat.write("call-2", ["optimizer_choice": "best_of_n"])
        chat.end()
        await show(phone)
        #expect(phone.state.status == .waiting(.otherDevice))
        #expect(!phone.state.isDone)
        #expect(server.saves.count == 1)
        // The page closes without it.
        server.webLeaves()
        clock.wake()
        await setupEventually("the change is saved") { phone.state.isDone }
        #expect(server["optimizer", "choice"] as? String == "best_of_n")
    }

    @Test func thePhoneSeesThatTheOpenWebPageTookIt() async {
        let phone = await afterFirstTurn()
        chat.begin()
        await show(phone)
        server.now += 31
        server.web { $0.apply(.init(id: "", turnBegan: nil, fields: ["job_name": .string("Site")])) }
        chat.write("call-2", ["optimizer_choice": "best_of_n"])
        chat.end()
        await show(phone)
        server.web { $0.apply(.init(id: "", turnBegan: nil, fields: ["optimizer_choice": .string("best_of_n")])) }
        clock.wake()
        await setupEventually("the phone sees the change") { phone.state.isDone }
        #expect(server.saves.count == 1)
    }

    @Test func thePhoneWaitsForTheAgentsOwnSave() async {
        let phone = await afterFirstTurn()
        chat.begin()
        await show(phone)
        chat.write("call-2", ["optimizer_choice": "best_of_n"])
        server.agentTakesLease()
        await show(phone)
        #expect(phone.state.status == .waiting(.agent))
        server.now += 61
        clock.wake()
        await setupEventually("the change is saved") { phone.state.status == .saved }
    }

    // MARK: Failures

    @Test func aFailedSaveSaysSoAndCanRepeat() async {
        let phone = await afterFirstTurn()
        chat.begin()
        await show(phone)
        chat.write("call-2", ["optimizer_choice": "best_of_n"])
        chat.end()
        server.isOnline = false
        await show(phone)
        #expect(phone.state.status == .failed(.noConnection))
        #expect(!phone.state.isDone)
        phone.retry()
        await settle(phone)
        #expect(phone.state.status == .failed(.noConnection))
        server.isOnline = true
        phone.retry()
        await settle(phone)
        #expect(phone.state.isDone)
        #expect(server["optimizer", "choice"] as? String == "best_of_n")
    }

    @Test(arguments: [false, true]) func aSaveWithALostAnswerIsNotRepeated(appRestarts: Bool) async {
        var phone = await afterFirstTurn()
        chat.begin()
        await show(phone)
        chat.write("call-2", ["optimizer_choice": "best_of_n", "job_name": "Site"])
        server.losesNextSave = true
        await show(phone)
        #expect(phone.state.status == .failed(.noConnection))
        // A person changes the engine before the phone looks again, and the agent changes the name again.
        server.webLeaves()
        server.web { $0.apply(.init(id: "", turnBegan: nil, fields: ["optimizer_choice": .string("auto")])) }
        server.webLeaves()
        chat.write("call-3", ["job_name": "Fast site"])
        chat.end()
        if appRestarts { phone = self.phone() }
        await show(phone)
        #expect(server["optimizer", "choice"] as? String == "auto")
        #expect(server["meta", "name"] as? String == "Fast site")
        #expect(phone.state.isDone)
    }

    @Test func aSetupThatAlwaysChangesEndsWithAMessage() async {
        let phone = await afterFirstTurn()
        chat.begin()
        await show(phone)
        chat.write("call-2", ["optimizer_choice": "best_of_n"])
        func change() {
            server.beforeSave = { [server] in
                var state = server.state!
                state["other"] = server.revision
                server.store(state)
                change()
            }
        }
        change()
        await show(phone)
        #expect(phone.state.status == .failed(.setupChanged))
    }

    /// The phone gets a typed secret without its value, so its save would erase the value for the web app.
    @Test func aSetupWithATypedSecretIsNotSavedFromThePhone() async {
        let phone = await afterFirstTurn()
        var state = server.state!
        var task = state["task"] as! [String: Any]
        var repo = task["repo"] as! [String: Any]
        repo["secrets"] = [["name": "TOKEN", "value": "typed", "allowedHosts": "a.example.com"]]
        task["repo"] = repo
        state["task"] = task
        server.store(state)
        chat.begin()
        await show(phone)
        chat.write("call-2", ["optimizer_choice": "best_of_n"])
        chat.end()
        await show(phone)
        let secrets = (server["task", "repo"] as? [String: Any])?["secrets"] as? [[String: String]]
        #expect(secrets?.first?["value"] == "typed")
        #expect(server.saves.count == 1)
        #expect(phone.state.status == .failed(.onComputer))
        // The web app puts the change in and starts from there.
        server.web { $0.apply(.init(id: "", turnBegan: nil, fields: ["optimizer_choice": .string("best_of_n")])) }
        phone.retry()
        await settle(phone)
        #expect(phone.state.isDone)
        #expect(server.saves.count == 1)
    }

    // MARK: What the agent reads

    @Test func theNextMessageHasTheChangesOfTheLastTurn() async throws {
        let phone = await afterFirstTurn()
        chat.begin()
        await show(phone)
        chat.write("call-2", ["job_name": "Site", "optimizer_choice": "best_of_n"])
        chat.end()
        // The person sends at once. The view did not tell the phone about the end of the turn yet.
        let fields = try #require(try await phone.agentFields(chat.state()))
        #expect(fields["job_name"] == .string("Site"))
        #expect(fields["optimizer_choice"] == .string("best_of_n"))
        #expect(fields["repository"] == .string("example/site"))
        #expect(server["meta", "name"] as? String == "Site")
    }

    @Test func aMessageWaitsForAChangeThatIsNotSaved() async throws {
        let phone = await afterFirstTurn()
        chat.begin()
        await show(phone)
        chat.write("call-2", ["job_name": "Site"])
        chat.end()
        server.isOnline = false
        await #expect(throws: RunSetupFailure.unreachable) { try await phone.agentFields(chat.state()) }
        // The next tap saves the change first.
        server.isOnline = true
        #expect(try await phone.agentFields(chat.state())?["job_name"] == .string("Site"))
        #expect(phone.state.isDone)
    }

    @Test func aMessageDoesNotGoWhileAnotherDeviceHoldsAnOpenChange() async throws {
        let phone = await afterFirstTurn()
        chat.begin()
        await show(phone)
        server.now += 31
        server.web { $0.apply(.init(id: "", turnBegan: nil, fields: ["job_name": .string("Site")])) }
        chat.write("call-2", ["optimizer_choice": "best_of_n"])
        chat.end()
        await #expect(throws: RunSetupFailure.refused(status: 409, code: "wizard.setup_draft.locked")) {
            try await phone.agentFields(chat.state())
        }
        server.webLeaves()
        clock.wake()
        await setupEventually("the change is saved") { phone.state.isDone }
        #expect(try await phone.agentFields(chat.state())?["optimizer_choice"] == .string("best_of_n"))
    }

    @Test func aChatWithAStartedRunSendsNoSetup() async throws {
        let phone = await afterFirstTurn()
        server.startsRun()
        #expect(try await phone.agentFields(chat.state()) == nil)
    }

    // MARK: What the phone may not write

    @Test func aClosedPartIsNamedAndTheRestIsSaved() async {
        var phone = await afterFirstTurn()
        chat.begin()
        await show(phone)
        chat.write("call-2", ["workspace_deleted": ["old.py"], "staged_dataset_id": "staged-1", "job_name": "Site"])
        chat.end()
        await show(phone)
        #expect(server["meta", "name"] as? String == "Site")
        #expect(phone.state.isDone)
        #expect(phone.state.unsaved == [.dataset, .deletedFiles])
        phone = self.phone()
        #expect(phone.state.unsaved == [.dataset, .deletedFiles])
        phone.dismissNotes()
        #expect(self.phone().state.unsaved.isEmpty)
    }

    /// The answer to a repeat of a lost message gives only the ids of a turn that is over. Its changes come with
    /// the load.
    @Test func aTurnThatDidNotLoadYetIsNotDone() async throws {
        let turns = FakeTurnServer()
        let model = ChatModel(newChat: { turns.source($0) }, pace: FakeChatClock().pace)
        let composer = ChatComposer(chat: model, client: turns.client(), locale: { "en" }, timeZone: { "UTC" })
        composer.start()
        composer.setText("Hello")
        (turns.fault, turns.faultStays) = (.losesReply, true)
        await composer.tap()
        turns.finish(
            tools: [
                .object([
                    "id": .string("call-1"), "tool": .string("update_wizard_state"), "status": .string("done"),
                    "payload": .object([
                        "result": .object(["wizard_state": .object(["job_name": .string("Site")])])
                    ]),
                ])
            ])
        turns.fault = nil
        turns.routes["/agent/conversations/c-1"] = { _ in (500, .null) }
        await composer.tap()
        #expect(model.state.conversationID == "c-1")

        let phone = RunSetupPatches(conversationID: "c-1", connection: server, store: store, pace: clock.pace)
        phone.open()
        phone.follow(model.state)
        await settle(phone)
        #expect(!phone.state.isDone)
        await #expect(throws: RunSetupFailure.unreachable) { try await phone.agentFields(model.state) }
        #expect(server.requests.isEmpty)

        turns.routes = [:]
        await model.refresh()
        phone.follow(model.state)
        await settle(phone)
        #expect(phone.state.isDone)
        #expect(server["meta", "name"] as? String == "Site")
        composer.stop()
    }

    // MARK: A chat that this phone does not know

    @Test func anOlderTurnOfAnotherDeviceStaysAsItIs() async {
        chat.begin()
        chat.write("call-1", ["repository": "example/site", "optimizer_choice": "gepa"])
        chat.end()
        server.web {
            $0.apply(.init(id: "", turnBegan: nil, fields: ["repository": .string("example/site")]))
        }
        server.webLeaves()
        chat.begin()
        chat.write("call-2", ["task_objective": "Faster"])
        chat.end()
        let phone = phone()
        await show(phone)
        // The page saved after the first turn. Nobody saved after the second message.
        #expect(server["optimizer", "choice"] as? String == "auto")
        #expect(server["task", "objective"] as? String == "Faster")
    }

    @Test func olderMessagesThatLoadLaterChangeNothing() async {
        chat.begin()
        chat.write("call-0", ["optimizer_choice": "gepa"])
        chat.end()
        chat.begin()
        chat.write("call-1", ["optimizer_choice": "best_of_n"])
        chat.end()
        let phone = phone()
        await show(phone, last: 2)
        await show(phone)
        #expect(server["optimizer", "choice"] as? String == "best_of_n")
        #expect(server.saves.count == 1)
    }

    @Test func aSetupWithAStartedRunGetsNoChange() async {
        let phone = await afterFirstTurn()
        server.startsRun()
        chat.begin()
        chat.write("call-2", ["optimizer_choice": "best_of_n"])
        chat.end()
        await show(phone)
        #expect(server.state == nil)
        #expect(phone.state.isDone)
        #expect(store.openSetup == nil)
    }

    @Test func aRunningTurnThatThePhoneMeetsLateIsNotTheStartingPoint() async {
        _ = await afterFirstTurn()
        chat.begin()
        // The web page took the change, and the person changed it again, all before the phone looks.
        server.web { $0.apply(.init(id: "", turnBegan: nil, fields: ["optimizer_choice": .string("auto")])) }
        server.webLeaves()
        let phone = phone()
        await show(phone)
        chat.write("call-2", ["optimizer_choice": "best_of_n"])
        await show(phone)
        #expect(server["optimizer", "choice"] as? String == "auto")
        #expect(phone.state.otherDeviceWon)
    }
}
