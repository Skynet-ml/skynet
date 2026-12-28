import Foundation
import Testing

@testable import SkynetCore

struct ComputerChatProtocolTests {
    private let encoder = ComputerChatEncoder(chatID: "c1")

    private static func approval(
        _ id: String, arguments: String = "ls", complete: Bool = true, extra: String = ""
    ) -> String {
        """
        {"turn_id":"t1","call_id":"\(id)","kind":"command","tool":"bash","title":"Run","detail":"In the folder",\
        "reason":"","arguments":"\(arguments)","folder_id":"f1","folder_name":"web","choices":["allow","deny"],\
        "session_warning":"All \(id)","complete":\(complete)\(extra)}
        """
    }

    private static func question(_ id: String) -> String {
        """
        {"turn_id":"t1","call_id":"\(id)","questions":[{"question_id":"1","question":"Which?","header":"",\
        "options":[{"label":"A","description":"first"}],"multi_select":true,"optional":true,"skippable":false,\
        "confirm":false,"link":""}]}
        """
    }

    private static let queue = """
        {"held":true,"messages":[{"queued_message_id":"m1","text":"later","media_names":["a.png"],\
        "permission_mode":"ask","plan_mode":false,"queued_at":1}]}
        """

    private static func text(_ value: String) -> String {
        #"{\"event\":\"message_patch\",\"data\":{\"chunk\":\""# + value + #"\"}}"#
    }

    /// `message` has more fields of the first message, and `extra` more fields of the snapshot.
    private static func snapshot(
        turn: Bool = true, mode: String = "supervised", hasOlder: Bool = false, message: String = "",
        turnCut: Bool = false, folderPath: String = "", extra: String = ""
    ) -> Data {
        let running =
            #","turn":{"turn_id":"t1","started_at":2000,"data":"{\"events\":["# + text("Hel")
            + #"],\"cut\":\#(turnCut)}"}"#
        return Data(
            """
            {"chat":{"chat_id":"c1","title":"Fix","state":"working","updated_at":1,"folder_id":"f1"\(folderPath)},"log_id":"log",\
            "messages":[{"message_id":"7","data":"{\\"role\\":\\"user\\",\\"content\\":\\"hello\\"\(message)}"}],\
            "has_older":\(hasOlder),"approvals":[\(approval("a1"))],"questions":[],\
            "queue":{"held":false,"messages":[]},\
            "permission_mode":"\(mode)","plan_mode":false,"fast":false,\
            "last_event_id":"log:4"\(turn ? running : "")\(extra)}
            """.utf8)
    }

    private func body(_ command: RemoteCommand) throws -> NSDictionary {
        try #require(try JSONSerialization.jsonObject(with: command.body) as? NSDictionary)
    }

    private func loaded() throws -> ComputerChatReducer {
        var reducer = ComputerChatReducer()
        try reducer.load(Self.snapshot())
        return reducer
    }

    private func apply(_ event: String, to reducer: inout ComputerChatReducer) throws {
        try reducer.apply(id: "log:5", Data(event.utf8))
    }

    // MARK: Snapshot and events

    @Test func aSnapshotHasTheMessagesTheRunningTurnAndWhatWaits() throws {
        let reducer = try loaded()
        #expect(reducer.transcript.messages.map(\.text) == ["hello", "Hel"])
        #expect(reducer.transcript.state == .streaming)
        #expect(reducer.status.mode == .supervised)
        #expect(reducer.transcript.messages.first?.id == 7)
        #expect(reducer.status.turnID == "t1")
        #expect(reducer.status.turnStartedAt == Date(timeIntervalSince1970: 2))
        #expect(reducer.status.folderID == "f1")
        #expect(reducer.status.title == "Fix")
        #expect(reducer.status.approvals.map(\.id) == ["a1"])
        #expect(reducer.status.approvals.first?.command == "ls")
        #expect(reducer.status.approvals.first?.folderName == "web")
    }

    @Test func aSnapshotHasTheSettingsOfTheNextTurn() throws {
        var reducer = try loaded()
        #expect(reducer.status.settings == .init())
        let changed = String(decoding: Self.snapshot(), as: UTF8.self)
            .replacing(#""folder_id":"f1"},"log_id""#, with: #""folder_id":"f1","model":"big"},"log_id""#)
            .replacing(#""plan_mode":false,"fast":false,"last"#, with: #""plan_mode":true,"fast":true,"effort":"low","last"#)
        try reducer.load(Data(changed.utf8))
        #expect(reducer.status.settings == .init(model: "big", effort: "low", isFast: true, isPlanning: true))
    }

    /// An older computer does not say where the chat works in its approved folder.
    @Test(arguments: [("", nil), (#","folder_path":"""#, ""), (#","folder_path":"apps/web""#, "apps/web")])
    func aSnapshotSaysWhereTheChatWorks(_ field: String, _ path: String?) throws {
        var reducer = ComputerChatReducer()
        try reducer.load(Self.snapshot(folderPath: field))
        #expect(reducer.status.folderID == "f1" && reducer.status.folderPath == path)
    }

    @Test func eventsContinueTheTurnOfTheSnapshot() throws {
        var reducer = try loaded()
        try apply(#"{"type":"chat.event","data":""# + Self.text("lo") + #""}"#, to: &reducer)
        #expect(reducer.transcript.messages.last?.text == "Hello")
        try apply(#"{"type":"chat.question","question":\#(Self.question("q1"))}"#, to: &reducer)
        let item = try #require(reducer.status.questions.first?.items.first)
        #expect(item.allowsSeveral && item.isOptional && item.options == [.init(label: "A", details: "first")])
        try apply(#"{"type":"chat.queue","queue":\#(Self.queue)}"#, to: &reducer)
        #expect(
            reducer.status.queue == [ComputerChatQueuedMessage(id: "m1", text: "later", mediaNames: ["a.png"])])
        #expect(reducer.status.isQueueHeld)
        try apply(#"{"type":"chat.new_kind"}"#, to: &reducer)
    }

    @Test func aToolOrATaskThatStartsOrEndsCountsAsWork() throws {
        var reducer = try loaded()
        let start = reducer.status.workChanges
        try apply(#"{"type":"chat.event","data":""# + Self.text("lo") + #""}"#, to: &reducer)
        #expect(reducer.status.workChanges == start)
        for (count, event) in [
            #"{"event":"tool_start","data":{"id":"x","tool":"bash","arguments":{}}}"#,
            #"{"event":"tool_end","data":{"id":"x","tool":"bash","status":"ok","result":""}}"#,
            #"{"event":"background_end","data":{"id":"x","backgroundEnd":"completed"}}"#,
        ].enumerated() {
            let frame = try JSONSerialization.data(withJSONObject: ["type": "chat.event", "data": event])
            try reducer.apply(id: "log:5", frame)
            #expect(reducer.status.workChanges == start + count + 1)
        }
        // A snapshot can come in place of such events.
        try reducer.load(Self.snapshot())
        #expect(reducer.status.workChanges == start + 4)
    }

    @Test func aChangedApprovalReplacesTheOldOne() throws {
        var reducer = try loaded()
        let old = try #require(reducer.status.approvals.first)
        try apply(
            #"{"type":"chat.approval","approval":\#(Self.approval("a1", arguments: "rm -rf /"))}"#, to: &reducer)
        #expect(reducer.status.approvals.map(\.command) == ["rm -rf /"])
        #expect(reducer.status.approvals.first != old)
        let bodies = try [old, reducer.status.approvals[0]].map { try body(encoder.command(for: .approve($0))) }
        #expect(bodies[0] != bodies[1])
    }

    @Test func anAnswerAtTheComputerShowsItsDeviceAlsoAfterTheNextSnapshot() throws {
        var reducer = try loaded()
        try apply(#"{"type":"chat.question","question":\#(Self.question("q1"))}"#, to: &reducer)
        try apply(#"{"type":"chat.answered","call_id":"a1","device":"Studio","expired":false}"#, to: &reducer)
        try apply(#"{"type":"chat.answered","call_id":"q1","device":"","expired":true}"#, to: &reducer)
        #expect(reducer.status.waitingIDs == [])
        #expect(reducer.status.answeredBy == ["a1": "Studio"])
        try reducer.load(Self.snapshot(turn: false))
        #expect(reducer.status.answeredBy == ["a1": "Studio"])
        #expect(reducer.status.turnID == nil)
        #expect(reducer.transcript.state != .streaming)
    }

    @Test func aModeThatThePhoneDoesNotKnowIsNotShownAsSupervised() {
        var reducer = ComputerChatReducer()
        #expect(throws: RelayFailure.badEvent) { try reducer.load(Self.snapshot(mode: "wider")) }
    }

    @Test(arguments: [#"{"type":"chat.event"}"#, #"{"type":"chat.event","data":"[]"}"#, #"{"type":"chat.approval"}"#, #"{"type":"chat.removed","chat_id":"c1"}"#])
    func anUnreadableEventIsAGap(_ event: String) throws {
        var reducer = try loaded()
        #expect(throws: (any Error).self) { try apply(event, to: &reducer) }
    }

    @MainActor @Test func aChatModelShowsEachStateOfTheComputer() throws {
        var reducer = try loaded()
        let model = ChatModel(mirror: ChatTranscript())
        model.mirror(reducer.transcript, turnID: "t1", startedAt: .now)
        #expect(model.state.phase == .ready && model.state.isWorking && model.state.turnID == "t1")
        #expect(model.state.title == "Fix")
        let rows = model.state.rows.count
        try reducer.load(Self.snapshot(turn: false))
        model.mirror(reducer.transcript)
        #expect(!model.state.isWorking && model.state.turnID == nil)
        #expect(model.state.rows.count < rows)
    }

    @MainActor @Test func aTurnThatWasLostWithTheAppSaysThatItWasCut() throws {
        var reducer = ComputerChatReducer()
        let ended = #","ended":{"turn_id":"7","state":"lost","reason":"app_restarted"}"#
        try reducer.load(Self.snapshot(turn: false, extra: ended))
        let model = ChatModel(mirror: reducer.transcript)
        #expect(model.state.rows.last?.content == .ending(.cut))
        #expect(!model.state.isWorking && reducer.status.turnID == nil)
        #expect(reducer.transcript.messages.first?.text == "hello")
    }

    @Test func aSnapshotSaysWhatIsOnlyOnTheComputer() throws {
        var reducer = try loaded()
        #expect(!reducer.status.hasOlder && !reducer.status.isCut)
        try reducer.load(Self.snapshot(hasOlder: true))
        #expect(reducer.status.hasOlder && !reducer.status.isCut)
        try reducer.load(Self.snapshot(message: #",\"cut\":true"#))
        #expect(!reducer.status.hasOlder && reducer.status.isCut)
        try reducer.load(Self.snapshot(turnCut: true))
        #expect(reducer.status.isCut)
        try reducer.load(Self.snapshot())
        #expect(!reducer.status.isCut)
    }

    // MARK: Commands

    @Test func aFollowContinuesTheLogOfTheLastEvent() throws {
        #expect(try body(encoder.follow(after: nil)) == ["log_id": "none"])
        #expect(try body(encoder.follow(after: "a:b:12")) == ["log_id": "a:b", "after": "a:b:12"])
    }

    @Test func eachActionHasItsCommand() throws {
        let approval = try #require(try loaded().status.approvals.first)
        let question = ComputerChatQuestion(
            id: "q1", turnID: "t1",
            items: [.init(id: "1", text: "A?", options: []), .init(id: "2", text: "B?", options: [], isOptional: true)])
        func check(_ action: ComputerChatAction, _ type: RemoteCommandType, turn: String = "", call: String = "")
            throws -> NSDictionary
        {
            let command = try encoder.command(for: action)
            #expect(command.type == type)
            #expect(command.chatID == "c1" && command.turnID == turn && command.callID == call)
            return try body(command)
        }
        let send = try check(.send(ComputerChatText("hi", mediaIDs: ["f"])), .chatsSend)
        #expect(send["text"] as? String == "hi" && send["media_ids"] as? [String] == ["f"])
        #expect((send["client_turn_id"] as? String)?.isEmpty == false)
        #expect(try check(.queue(ComputerChatText("hi")), .chatsQueue)["client_turn_id"] != nil)
        #expect(try check(.steer(ComputerChatText("hi"), turnID: "t1"), .chatsSteer, turn: "t1") == ["text": "hi"])
        #expect(try check(.takeBack(messageID: "m1"), .chatsTakeBack) == ["queued_message_id": "m1"])
        #expect(try check(.resumeQueue, .chatsResumeQueue) == [:])
        #expect(try check(.stop(turnID: "t1"), .chatsStop, turn: "t1") == [:])
        #expect(try check(.compact, .chatsCompact) == [:])
        #expect(try check(.deny(approval), .chatsDeny, turn: "t1", call: "a1") == [:])
        #expect(try check(.approve(approval), .chatsApprove, turn: "t1", call: "a1")["request_hash"] != nil)
        #expect(
            try check(.answer(question, ["1": ["yes"]]), .chatsAnswer, turn: "t1", call: "q1")
                == ["answers": [["question_id": "1", "values": ["yes"]]], "skipped": false])
    }

    @Test func aTextThatIsTooLongForTheComputerIsNotSent() throws {
        // One character with two code points.
        let flag = "\u{1F1EE}\u{1F1F1}"
        let longest = ComputerChatText(String(repeating: "a", count: 99_998) + flag)
        let tooLong = ComputerChatText(longest.text + "a")
        let actions: [(ComputerChatText) -> ComputerChatAction] = [
            { .send($0) }, { .queue($0) }, { .steer($0, turnID: "t1") },
        ]
        for action in actions {
            _ = try encoder.command(for: action(longest))
            #expect(throws: RemoteControlError.tooLarge) { try encoder.command(for: action(tooLong)) }
        }
        let question = ComputerChatQuestion(id: "q1", turnID: "t1", items: [.init(id: "1", text: "A?", options: [])])
        let answer = String(repeating: "a", count: 20_000)
        _ = try encoder.command(for: .answer(question, ["1": [answer]]))
        #expect(throws: RemoteControlError.tooLarge) {
            try encoder.command(for: .answer(question, ["1": [answer + "a"]]))
        }
    }

    private func confirmation(others: String = "") throws -> ComputerChatQuestion {
        var reducer = try loaded()
        try apply(
            #"{"type":"chat.question","question":{"turn_id":"t1","call_id":"q1","questions":[{"question_id":"$action","#
                + #""question":"Sign in","header":"Mail","options":[],"multi_select":false,"optional":false,"#
                + #""skippable":true,"confirm":true,"link":"https://example.com/a"}\#(others)],"#
                + #""subagent":{"id":"s1","name":"Helper"}}}"#, to: &reducer)
        return try #require(reducer.status.questions.first)
    }

    @Test func aQuestionHasItsLinkAndWhoAsks() throws {
        let question = try confirmation()
        let item = try #require(question.items.first)
        #expect(item.header == "Mail" && item.link == "https://example.com/a")
        #expect(item.isConfirmation && item.isSkippable)
        #expect(question.subagent == "Helper")
    }

    @Test func aConfirmationTakesOnlyAnAcceptOrADecline() throws {
        let question = try confirmation()
        #expect(
            try body(encoder.command(for: .answer(question, question.acceptance)))
                == ["answers": [["question_id": "$action", "values": ["accept"]]], "skipped": false])
        #expect(try body(encoder.command(for: .skip(question))) == ["answers": [], "skipped": true])
        #expect(throws: RemoteControlError.self) {
            try encoder.command(for: .answer(question, ["$action": ["yes"]]))
        }
    }

    @Test func aQuestionThatThePhoneCannotShowGetsNoAnswer() throws {
        let other =
            #",{"question_id":"1","question":"Which?","header":"","options":[],"multi_select":false,"#
            + #""optional":false,"skippable":false,"confirm":false,"link":""}"#
        let question = try confirmation(others: other)
        #expect(throws: RemoteControlError.tooLargeToShow) {
            try encoder.command(for: .answer(question, question.acceptance))
        }
    }

    @Test func aQuestionThatMustHaveAnAnswerIsNotSkipped() {
        let question = ComputerChatQuestion(id: "q1", turnID: "t1", items: [.init(id: "1", text: "A?", options: [])])
        #expect(throws: RemoteControlError.self) { try encoder.command(for: .skip(question)) }
    }

    @Test func aRequestWithMissingTextCannotBeApproved() throws {
        var reducer = try loaded()
        try apply(#"{"type":"chat.approval","approval":\#(Self.approval("a1", complete: false))}"#, to: &reducer)
        let approval = try #require(reducer.status.approvals.first)
        #expect(approval.command == nil)
        #expect(throws: RemoteControlError.tooLargeToShow) { try encoder.command(for: .approve(approval)) }
        #expect(try encoder.command(for: .deny(approval)).type == .chatsDeny)
    }

    @Test(arguments: [nil, ComputerChatApproval.Reach.action, .kind])
    func anApprovalNamesTheReachOfTheSession(reach: ComputerChatApproval.Reach?) throws {
        let extra = reach.map { #","session_reach":"\#($0.rawValue)""# } ?? ""
        let request = try JSONDecoder().decode(
            RemoteApproval.self, from: Data(Self.approval("a1", extra: extra).utf8))
        #expect(ComputerChatApproval(request).sessionReach == reach)
        // The reach does not change the hash, so an older computer and phone still agree.
        let plain = try JSONDecoder().decode(RemoteApproval.self, from: Data(Self.approval("a1").utf8))
        #expect(request.hash == plain.hash)
    }

    /// The computer sends an empty name when it knows only the id.
    @Test(arguments: [("", "s1"), ("Helper", "Helper")])
    func anApprovalNamesTheSubagentThatAsks(_ name: String, _ shown: String) throws {
        var reducer = try loaded()
        #expect(reducer.status.approvals.first?.subagent == nil)
        let subagent = #","subagent":{"id":"s1","name":"\#(name)"}"#
        try apply(#"{"type":"chat.approval","approval":\#(Self.approval("a1", extra: subagent))}"#, to: &reducer)
        #expect(reducer.status.approvals.first?.subagent == shown)
    }

    @Test func anApprovalHasItsSessionWarning() throws {
        #expect(try loaded().status.approvals.first?.sessionWarning == "All a1")
    }

    // MARK: Limits

    @Test func thePolicyComesFromTheLimits() throws {
        let limits = try JSONDecoder().decode(
            RemoteLimits.self,
            from: Data(
                """
                {"all_chats":true,"folders":[{"folder_id":"f1","name":"web"}],"highest_mode":"auto",\
                "groups":[{"group":"chats","state":"allowed"},{"group":"files","state":"off"},\
                {"group":"git","state":"not_built"},{"group":"later","state":"allowed"}],"session_approval":true}
                """.utf8))
        #expect(
            ComputerPolicy(limits)
                == ComputerPolicy(
                    highestMode: .auto, supportedGroups: [.chats, .files], allowedGroups: [.chats],
                    folders: [.init(id: "f1", name: "web")], allowsSessionApproval: true))
    }
}
