import Foundation
import Testing

@testable import SkynetCore

@MainActor
struct ChatModelTests {
    let server = FakeChatBackend()
    let clock = FakeChatClock()

    private func model() -> ChatModel { ChatModel(source: server.source, pace: clock.pace) }

    private func texts(_ model: ChatModel) -> [String] {
        model.state.rows.compactMap { row in
            switch row.content {
            case let .user(message): message.text
            case let .answer(text): text
            default: nil
            }
        }
    }

    private func ending(_ model: ChatModel) -> ChatEnding? {
        if case let .ending(ending)? = model.state.rows.last?.content { ending } else { nil }
    }

    /// A chat with one old turn, and the fixture's turn that runs now.
    private func run(_ fixture: ChatFixture) {
        server.turnID = "t-1"
        server.log = fixture.log
        server.rows = FakeChatBackend.turns(1)
        // The server stores the person's messages at once, and the reply only at the end.
        server.rows += StoredChats.rows(fixture.name).filter { $0.object?["role"] == .string("user") }
        server.endsStreams = false
    }

    /// The turn ended on the server.
    private func end(_ fixture: ChatFixture) {
        server.turnID = nil
        server.version += 1
        server.rows = FakeChatBackend.turns(1) + StoredChats.rows(fixture.name)
    }

    private func isQuiet(_ model: ChatModel) -> Bool {
        model.state.phase == .ready && model.state.connection == .idle && !model.state.isWorking
    }

    // MARK: Read

    @Test func theNewestPageComesFirstAndOlderPagesKeepTheirPlace() async {
        server.rows = FakeChatBackend.turns(100)
        let model = model()
        await model.refresh()
        #expect(server.requests == ["GET /agent/conversations/c-1?limit=40"])
        #expect(texts(model).first == "Question 80")
        #expect(texts(model).last == "Answer 99")
        while model.state.hasOlder {
            let before = model.state.rows
            await model.loadOlder()
            // The old rows are the end of the new ones, and the anchor is the row that was the first one.
            #expect(Array(model.state.rows.suffix(before.count)) == before)
            #expect(model.state.olderAnchor == before.first?.id)
        }
        #expect(texts(model) == (0..<100).flatMap { ["Question \($0)", "Answer \($0)"] })
        #expect(Set(model.state.rows.map(\.id)).count == model.state.rows.count)
        #expect(server.requests.last == "GET /agent/conversations/c-1?limit=40&before_id=41")
        #expect(!model.state.end.hasNewMessages)
    }

    /// The page can begin in the middle of a turn. Its rows keep their names when the rest comes.
    @Test func aPageThatCutsATurnKeepsItsRows() async {
        let steps = ChatJSON.array([.object(["id": .string("agent"), "state": .string("done")])])
        server.rows = [FakeChatBackend.message(1, "user", "First", ["start_steps": steps])]
        server.rows += [FakeChatBackend.message(2, "assistant", "Hi", ["model": .string("m")])]
        server.rows += FakeChatBackend.turns(19, first: 3)
        server.rows += [FakeChatBackend.message(41, "user", "Last")]
        let model = model()
        await model.refresh()
        let before = model.state.rows
        #expect(texts(model).first == "Hi")
        await model.loadOlder()
        #expect(Array(model.state.rows.suffix(before.count)) == before)
        #expect(texts(model).prefix(2) == ["First", "Hi"])
    }

    @Test func aMessageBetweenTwoPagesMakesNoGapAndNoRepeat() async {
        server.rows = FakeChatBackend.turns(50)
        let model = model()
        await model.refresh()
        server.rows += FakeChatBackend.turns(1, first: 101)
        server.version += 1
        await model.loadOlder()
        await model.refresh()
        #expect(texts(model).count == 82)
        #expect(Set(model.state.rows.map(\.id)).count == model.state.rows.count)
        await model.loadOlder()
        #expect(texts(model).count == 102)
        #expect(!model.state.hasOlder)
    }

    @Test func aLongAbsenceLeavesNoGap() async {
        server.rows = FakeChatBackend.turns(50)
        let model = model()
        await model.refresh()
        server.rows = FakeChatBackend.turns(100)
        await model.refresh()
        #expect(texts(model).count == 40)
        #expect(model.state.hasOlder)
        while model.state.hasOlder { await model.loadOlder() }
        #expect(texts(model) == (0..<100).flatMap { ["Question \($0)", "Answer \($0)"] })
    }

    @Test func aLateOlderPageDoesNotReplaceNewerState() async {
        server.rows = FakeChatBackend.turns(50)
        let model = model()
        await model.refresh()
        let gate = ChatGate()
        server.beforeDetail = { if $0["before_id"] != nil { await gate.pass() } }
        let load = Task { await model.loadOlder() }
        await chatEventually("older page waits") { gate.isReached }
        // The person changed the chat on the web, so the old page is no part of it any more.
        server.rows = FakeChatBackend.turns(1, first: 201)
        await model.refresh()
        gate.open()
        await load.value
        #expect(texts(model) == ["Question 0", "Answer 0"])
        #expect(!model.state.hasOlder)
        #expect(!model.state.isLoadingOlder)
    }

    @Test func aFailedOlderPageCanTryAgain() async {
        server.rows = FakeChatBackend.turns(50)
        let model = model()
        await model.refresh()
        server.isOnline = false
        await model.loadOlder()
        #expect(model.state.olderFailure == .unreachable)
        server.isOnline = true
        await model.loadOlder()
        #expect(model.state.olderFailure == nil)
        #expect(texts(model).count == 80)
    }

    @Test func aFailedFirstLoadCanTryAgainAndADeletedChatSaysSo() async {
        server.isOnline = false
        let model = model()
        await model.refresh()
        #expect(model.state.phase == .failed(.unreachable))
        server.isOnline = true
        server.rows = FakeChatBackend.turns(1)
        await model.refresh()
        #expect(model.state.phase == .ready)
        server.detailStatus = 404
        await model.refresh()
        #expect(model.state.phase == .notFound)
        #expect(model.state.rows.isEmpty)
    }

    /// Each message as `question` or `answer`, with the messages that the server put in later.
    private func longChat(with parts: [ChatJSON], after id: Int) -> [ChatJSON] {
        let rows = FakeChatBackend.turns(100)
        let index = rows.firstIndex { $0.object!["id"]!.int == id }!
        return Array(rows[...index]) + parts + rows[(index + 1)...]
    }

    /// A subagent of an old turn ends. Its part takes a place between messages that the phone has already.
    @Test(arguments: [nil, 199]) func aPartThatComesBetweenOlderMessagesShows(nextOpen: Int?) async {
        server.rows = FakeChatBackend.turns(100)
        server.openFrom = 101
        let model = model()
        model.start()
        await chatEventually("ready") { model.state.phase == .ready }
        await model.loadOlder()
        await model.loadOlder()
        #expect(texts(model).first == "Question 40")
        // The turn 50 has the messages 101 and 102.
        server.rows = longChat(with: [FakeChatBackend.message(900, "assistant", "Late part")], after: 102)
        await model.refresh()
        #expect(!texts(model).contains("Late part"))
        server.openFrom = nextOpen
        await chatEventually("quiet") { clock.sleeping == [15] }
        let count = server.requests.count
        clock.wake()
        await chatEventually("shows") { texts(model).contains("Late part") }
        let shown = texts(model)
        #expect(shown.firstIndex(of: "Late part") == shown.firstIndex(of: "Answer 50")! + 1)
        #expect(shown.first == "Question 40")
        #expect(shown.count == 121)
        // One question, and then the pages down to the message 101.
        #expect(server.requests.count == count + 4)
        await chatEventually("quiet") { clock.sleeping == [15] }
        clock.wake()
        await chatEventually("quiet") { server.requests.count == count + 5 && clock.sleeping == [15] }
        model.stop()
    }

    /// The phone has no older pages, so there is nothing to read again.
    @Test func theEndOfAnOldTurnReadsOnlyWhatThePhoneHas() async {
        server.rows = FakeChatBackend.turns(100)
        server.openFrom = 101
        let model = model()
        await model.refresh()
        server.openFrom = nil
        await model.refresh()
        #expect(server.requests == Array(repeating: "GET /agent/conversations/c-1?limit=40", count: 2))
    }

    /// The live turn stays on the screen, and the part of the earlier turn comes after its end.
    @Test func aPartOfAnOlderTurnComesAfterTheLiveOne() async {
        let fixture = ChatFixture.named("text")
        run(fixture)
        server.openFrom = 1
        server.log = Array(fixture.log.prefix(4))
        let model = model()
        model.start()
        await chatEventually("live") { model.place == "4" }
        end(fixture)
        server.rows.insert(FakeChatBackend.message(900, "assistant", "Late part"), at: 2)
        server.openFrom = nil
        for event in fixture.log.dropFirst(4) { server.streams[0].send(event) }
        server.streams[0].endTurn()
        await chatEventually("both") { texts(model).contains("Late part") && isQuiet(model) }
        #expect(texts(model) == ["Question 0", "Answer 0", "Late part"] + wholeTexts(fixture).dropFirst(2))
        model.stop()
    }

    /// Another device wrote an earlier message again, so the first message here is gone.
    @Test func anOlderPageWhoseBorderIsGoneLoadsTheChatAgain() async {
        server.rows = FakeChatBackend.turns(50)
        let model = model()
        await model.refresh()
        #expect(texts(model).first == "Question 30")
        server.rows = FakeChatBackend.turns(10)
        await model.loadOlder()
        #expect(model.state.phase == .ready)
        #expect(model.state.olderFailure == nil)
        #expect(!model.state.isLoadingOlder)
        #expect(texts(model).count == 20)
        #expect(!model.state.hasOlder)
    }

    /// A reply that the server lost has no id. It stays one time at the border of two pages.
    @Test func aReplyWithNoIDShowsOnce() async {
        server.rows = FakeChatBackend.turns(21)
        let lost = ChatJSON.object([
            "role": .string("assistant"), "content": .string("Lost part"),
            "created_at": .string("2026-12-27T10:00:00Z"),
        ])
        // After the message 2, which is the last one of the older page.
        let model = model()
        await model.refresh()
        #expect(texts(model).first == "Question 1")
        server.rows.insert(lost, at: 2)
        await model.loadOlder()
        #expect(texts(model).prefix(4) == ["Question 0", "Answer 0", "Lost part", "Question 1"])
        await model.refresh()
        #expect(texts(model).filter { $0 == "Lost part" }.count == 1)
    }

    /// Nothing tells that a background command ended, so the page is read again while one runs.
    @Test func aBackgroundCommandWithNoEndIsReadAgain() async {
        func rows(_ end: [String: ChatJSON]) -> [ChatJSON] {
            [
                FakeChatBackend.message(1, "user", "Serve"),
                FakeChatBackend.message(
                    2, "assistant", "It runs.",
                    [
                        "tool_calls": .array([
                            .object([
                                "id": .string("b-1"), "tool": .string("exec_command"), "status": .string("done"),
                                "payload": .object(["background": .bool(true)].merging(end) { $1 }),
                            ])
                        ])
                    ]),
            ]
        }
        server.rows = rows([:])
        let model = model()
        model.start()
        await chatEventually("ready") { clock.sleeping == [15] }
        for _ in 0..<3 {
            let count = server.requests.count
            clock.wake()
            await chatEventually("asks") { server.requests.count > count && clock.sleeping == [15] }
        }
        #expect(server.requests.filter { $0.hasSuffix("limit=40") }.count == 1)
        server.rows = rows(["backgroundEnd": .string("lost")])
        clock.wake()
        await chatEventually("reads the page") { server.requests.filter { $0.hasSuffix("limit=40") }.count == 2 }
        // Now it has an end.
        for _ in 0..<5 {
            let count = server.requests.count
            await chatEventually("sleeps") { clock.sleeping == [15] }
            clock.wake()
            await chatEventually("asks") { server.requests.count > count }
        }
        #expect(server.requests.filter { $0.hasSuffix("limit=40") }.count == 2)
        model.stop()
    }

    // MARK: Live turn

    /// The app goes to the background after each event. The turn ends in the meantime, and the app comes back.
    @Test(arguments: StoredChats.names.filter { !["cut", "stop"].contains($0) }.map(ChatFixture.named))
    func aPauseAtEachEventLosesAndRepeatsNothing(_ fixture: ChatFixture) async throws {
        let end = try #require(fixture.log.firstIndex { ["done", "error"].contains($0.name) })
        for cut in 0...fixture.log.count {
            let test = ChatModelTests()
            let (server, model) = (test.server, test.model())
            test.run(fixture)
            server.log = Array(fixture.log.prefix(cut))
            let last = server.log.last?.lastEventID
            model.start()
            await chatEventually("\(cut) events") { server.streams.count == 1 && model.place == last }
            model.stop()
            test.end(fixture)
            server.log = fixture.log
            server.endsStreams = true
            model.start()
            await chatEventually("whole after \(cut)") { test.isQuiet(model) && test.clock.sleeping == [15] }
            // With no event yet, or after the last one, the stored chat has it all.
            let rejoins = cut > 0 && cut <= end
            #expect(server.streams.map(\.after) == (rejoins ? [nil, last] : [nil]))
            // Of this one, the server stores a text that came after the error.
            if rejoins || fixture.name != "error" {
                #expect(test.texts(model) == test.wholeTexts(fixture), "cut after \(cut)")
            }
            model.stop()
        }
    }

    /// The visible texts of the chat after the turn, from the contract.
    private func wholeTexts(_ fixture: ChatFixture) -> [String] {
        ["Question 0", "Answer 0"]
            + fixture.transcript.object!["messages"]!.array!.compactMap { $0.object!["text"]?.string }
    }

    @Test func aLiveTurnShowsItsTextAndItsWork() async {
        let fixture = ChatFixture.named("rejoin")
        run(fixture)
        server.log = Array(fixture.log.prefix(3))
        let model = model()
        model.start()
        await chatEventually("three events") { model.place == "3" }
        #expect(texts(model) == ["Question 0", "Answer 0", "Count to four", "one, "])
        #expect(model.state.earlierRows.map(\.id) == ["m1/user", "m2/answer"])
        #expect(model.state.connection == .live)
        #expect(model.state.isWorking)
        #expect(
            model.state.turnRows.last?.content == .working(since: Date(timeIntervalSince1970: 1_798_365_600.25)))
        let work = model.state.turnRows.compactMap { if case let .work(work) = $0.content { work } else { nil } }
        #expect(work.map(\.isRunning) == [true])

        // The person reads older text.
        model.setAtEnd(false)
        #expect(!model.state.end.hasNewMessages)
        server.streams[0].send(fixture.log[3])
        server.streams[0].send(fixture.log[4])
        await chatEventually("new text") { model.state.end.hasNewMessages }
        model.setAtEnd(true)
        #expect(!model.state.end.hasNewMessages)

        // The connection breaks two times, and the server sends the last events again.
        for _ in 0..<2 {
            let count = server.streams.count
            server.log = Array(fixture.log.dropFirst(5).prefix(count))
            server.streams.last?.drop()
            await chatEventually("rejoined") { server.streams.count == count + 1 }
        }
        await chatEventually("seven events") { model.place == "7" }
        #expect(server.streams.map(\.after) == [nil, "5", "6"])
        #expect(texts(model).last == "one, two, three, four.")
        server.log = []
        end(fixture)
        server.streams.last?.send(fixture.log[7])
        await chatEventually("done") { !model.state.isWorking }
        #expect(texts(model).last == "two, three, four.")
        server.streams.last?.endTurn()
        await chatEventually("quiet") { clock.sleeping == [15] }
        #expect(ending(model) == nil)
    }

    /// The stored copy of a turn takes the place of the live one, and no row gets another name.
    @Test func theStoredTurnKeepsTheNamesOfTheLiveRows() async {
        let fixture = ChatFixture.named("steer")
        run(fixture)
        server.log = Array(fixture.log.dropLast())
        let model = model()
        model.start()
        await chatEventually("live") { model.place == "9" }
        let live = model.state.rows.map(\.id)
        #expect(texts(model) == wholeTexts(fixture))
        model.stop()
        end(fixture)
        server.streamStatus = 410
        model.start()
        await chatEventually("stored") { isQuiet(model) && clock.sleeping == [15] }
        #expect(texts(model) == wholeTexts(fixture))
        #expect(model.state.rows.map(\.id) == live.filter { !$0.hasSuffix("/working") })
    }

    /// The server lost the log, but the turn goes on.
    @Test func aTurnThatNobodyCanFollowShowsItsAnswerAtTheEnd() async {
        let fixture = ChatFixture.named("text")
        run(fixture)
        server.streamStatus = 410
        let model = model()
        model.start()
        await chatEventually("waits") { clock.sleeps == [5] }
        #expect(model.state.isWorking)
        #expect(texts(model).last == fixture.userMessage)
        clock.wake()
        await chatEventually("asks again") { clock.sleeps == [5, 5] }
        // One join with no id, and then only short questions.
        #expect(server.requests.filter { $0.contains("/turns/") }.count == 1)
        #expect(server.requests.last == "GET /agent/conversations/c-1?limit=1")
        end(fixture)
        clock.wake()
        await chatEventually("whole") { !model.state.isWorking }
        #expect(texts(model) == wholeTexts(fixture))
        model.stop()
    }

    @Test func aLogThatIsLostInTheTurnKeepsTheTextSoFar() async {
        let fixture = ChatFixture.named("rejoin")
        run(fixture)
        server.log = Array(fixture.log.prefix(5))
        let model = model()
        model.start()
        await chatEventually("live") { model.place == "5" }
        server.streamStatus = 410
        server.streams[0].drop()
        await chatEventually("waits") { clock.sleeping == [5] }
        #expect(texts(model).last == "one, two, ")
        #expect(model.state.isWorking)
        #expect(model.state.connection == .idle)
        model.stop()
        end(fixture)
        model.start()
        await chatEventually("whole") { isQuiet(model) && clock.sleeping == [15] }
        #expect(texts(model) == wholeTexts(fixture))
    }

    /// After 410, the stored chat still names the turn, and a new join gives all its events.
    @Test func aLogThatRefusesTheLastPlaceIsReadFromItsStart() async {
        let fixture = ChatFixture.named("rejoin")
        run(fixture)
        server.log = Array(fixture.log.prefix(5))
        let model = model()
        model.start()
        await chatEventually("live") { model.place == "5" }
        server.refusesOldIDs = true
        server.log = Array(fixture.log.prefix(6))
        server.streams[0].drop()
        await chatEventually("again") { model.place == "6" }
        #expect(server.streams.map(\.after) == [nil, nil])
        #expect(texts(model).last == "one, two, three, ")
        #expect(model.state.isWorking)
        // A second refusal of the same turn asks only the stored chat.
        server.streams[1].drop()
        await chatEventually("waits") { clock.sleeping == [5] }
        #expect(server.streams.count == 2)
        #expect(texts(model).last == "one, two, three, ")
        #expect(model.state.isWorking)
        end(fixture)
        clock.wake()
        await chatEventually("whole") { isQuiet(model) && clock.sleeping == [15] }
        #expect(texts(model) == wholeTexts(fixture))
        model.stop()
    }

    /// No event of the turn tells a new name, and the chat does not load again when nothing else changes.
    @Test(arguments: [true, false]) func aNameFromTheWebShowsAfterALiveTurn(loadsInTheTurn: Bool) async {
        let fixture = ChatFixture.named("rejoin")
        run(fixture)
        server.log = Array(fixture.log.prefix(5))
        let model = model()
        model.start()
        await chatEventually("live") { model.place == "5" }
        server.title = "Renamed"
        server.version += 1
        if loadsInTheTurn {
            await model.refresh()
            #expect(model.state.title == "Renamed")
            #expect(model.state.isWorking)
            await chatEventually("follows again") { server.streams.count == 2 }
        }
        let log = fixture.log.withTurnEnd
        server.turnID = nil
        server.version += 1
        server.rows = FakeChatBackend.turns(1) + StoredChats.rows(fixture.name)
        for event in log[5...] { server.streams.last?.send(event) }
        await chatEventually("whole") { isQuiet(model) }
        await chatEventually("renamed") { model.state.title == "Renamed" }
        #expect(texts(model) == wholeTexts(fixture))
        model.stop()
    }

    /// The turn went on after the join from its start, so the next refusal is no loop.
    @Test func aLongTurnCanBeReadFromItsStartMoreThanOnce() async {
        let fixture = ChatFixture.named("rejoin")
        run(fixture)
        server.log = Array(fixture.log.prefix(5))
        let model = model()
        model.start()
        await chatEventually("live") { model.place == "5" }
        server.refusesOldIDs = true
        server.streams[0].drop()
        await chatEventually("again") { server.streams.count == 2 && model.place == "5" }
        server.streams[1].send(fixture.log[5])
        await chatEventually("goes on") { model.place == "6" }
        server.log = Array(fixture.log.prefix(7))
        server.streams[1].drop()
        await chatEventually("once more") { model.place == "7" }
        #expect(server.streams.map(\.after) == [nil, nil, nil])
        model.stop()
    }

    @Test func theEndOfTheOldEventsStaysOverAPause() async {
        let fixture = ChatFixture.named("rejoin")
        run(fixture)
        server.log = Array(fixture.log.prefix(5))
        let model = model()
        model.start()
        await chatEventually("live") { model.place == "5" }
        #expect(model.replayUntil == 5)
        model.stop()
        server.log = Array(fixture.log.prefix(7))
        model.start()
        await chatEventually("more") { model.place == "7" }
        #expect(model.replayUntil == 5)
        model.stop()
    }

    @Test(arguments: [true, false])
    func aNewLogStartsTheTurnAgain(detailWorks: Bool) async {
        let fixture = ChatFixture.named("tools")
        func log(_ name: String) -> [ServerSentEvent] {
            fixture.log.map { .init(name: $0.name, data: $0.data, lastEventID: "\(name):\($0.lastEventID)") }
        }
        run(fixture)
        server.log = Array(log("a").prefix(9))
        let model = model()
        model.start()
        await chatEventually("live") { model.place == "a:9" }
        server.log = log("b")
        // The new connection first sends the end of the new log, because it asked for the events after 9.
        if !detailWorks { server.detailStatus = 500 }
        server.streams[0].drop()
        await chatEventually("again") { !model.state.isWorking }
        #expect(server.streams.map(\.after) == [nil, "a:9", nil])
        #expect(texts(model) == wholeTexts(fixture))
        model.stop()
    }

    /// The server ends a stopped turn with `turn_end` alone. A connection that never gives it hides the end, and
    /// then the stored chat tells.
    @Test(arguments: [true, false]) func aTurnThatWasStoppedOnTheWebEndsHereToo(endArrives: Bool) async {
        let fixture = ChatFixture.named("stop")
        run(fixture)
        server.log = Array(fixture.log.prefix(8))
        let model = model()
        model.start()
        await chatEventually("live") { model.place == "8" }
        end(fixture)
        server.endsStreams = true
        if endArrives { server.streams[0].endTurn() } else { server.streams[0].close() }
        await chatEventually("ended") { isQuiet(model) && clock.sleeping == [15] }
        #expect((server.streams.count == 1) == endArrives)
        #expect(ending(model) == .cut)
        #expect(texts(model).last == "I found one ")
    }

    @Test func aLostConnectionSaysSoAndComesBack() async {
        let fixture = ChatFixture.named("text")
        run(fixture)
        server.log = Array(fixture.log.prefix(4))
        let model = model()
        model.start()
        await chatEventually("live") { model.place == "4" }
        server.isOnline = false
        server.streams[0].drop()
        await chatEventually("lost") { clock.sleeping == [15] }
        #expect(ending(model) == .lost)
        #expect(model.state.isOffline)
        server.isOnline = true
        server.log = fixture.log
        server.endsStreams = true
        clock.wake()
        await chatEventually("whole") { texts(model) == wholeTexts(fixture) && !model.state.isWorking }
        #expect(!model.state.isOffline)
        #expect(ending(model) == nil)
        model.stop()
    }

    @Test func theNetworkComesBackInATurn() async {
        let fixture = ChatFixture.named("text")
        run(fixture)
        server.log = Array(fixture.log.prefix(4))
        let model = model()
        model.start()
        await chatEventually("live") { model.place == "4" }
        model.networkChanged(isOnline: false)
        #expect(!model.state.hasNetwork)
        server.log = fixture.log
        model.networkChanged(isOnline: true)
        await chatEventually("done") { !model.state.isWorking }
        #expect(server.streams.map(\.after) == [nil, "4"])
        // The first connection is closed, so its events change nothing.
        server.streams[0].send(fixture.log[2])
        await chatSettle()
        #expect(texts(model) == wholeTexts(fixture))
        model.stop()
    }

    /// The stored chat does not know why a turn failed.
    @Test func aFailedTurnKeepsItsCode() async {
        let fixture = ChatFixture.named("error")
        run(fixture)
        server.endsStreams = true
        let model = model()
        model.start()
        await chatEventually("failed") { clock.sleeping == [15] && isQuiet(model) }
        let code = fixture.transcript.object?["error_code"]?.string
        #expect(ending(model) == .failed(code: code))
        end(fixture)
        await model.refresh()
        #expect(ending(model) == .failed(code: code))
        // The next message is newer than the failure.
        server.rows += FakeChatBackend.turns(1, first: 201)
        await model.refresh()
        #expect(ending(model) == nil)
        model.stop()
    }

    @Test func aTurnOfAnotherDeviceShowsWithNoTouch() async {
        server.rows = FakeChatBackend.turns(1)
        let model = model()
        model.start()
        await chatEventually("quiet") { clock.sleeps == [15] }
        clock.wake()
        await chatEventually("nothing new") { clock.sleeps == [15, 15] }
        #expect(server.requests.suffix(1) == ["GET /agent/conversations/c-1?limit=1"])
        let fixture = ChatFixture.named("text")
        run(fixture)
        // Without the end of the turn. The whole log ends the work at once, and a busy machine never sees it live.
        server.log = Array(fixture.log.prefix(4))
        server.version += 1
        clock.wake()
        await chatEventually("live") { model.state.isWorking && model.state.connection == .live }
        model.stop()
        #expect(model.state.connection == .idle)
    }

    @Test func anUnknownEventShowsARow() async {
        let fixture = ChatFixture.named("unknown")
        run(fixture)
        server.endsStreams = true
        let model = model()
        model.start()
        await chatEventually("done") { isQuiet(model) && clock.sleeping == [15] }
        let items = model.state.turnRows.flatMap { row -> [ChatWork.Item] in
            if case let .work(work) = row.content { work.items } else { [] }
        }
        #expect(items.map(\.id) == ["unknown-x_future_event", "tool-j1", "unknown-x_future_empty"])
        #expect(texts(model).last == "Hi there.")
        model.stop()
    }

    @Test func aCallThatAsksThePersonWaits() async throws {
        let fixture = ChatFixture.named("approval")
        let ask = try #require(fixture.log.firstIndex { $0.name == "pending_approval" })
        run(fixture)
        server.log = Array(fixture.log.prefix(ask + 1))
        let model = model()
        model.start()
        await chatEventually("asks") { model.place == fixture.log[ask].lastEventID }
        let states = model.state.turnRows.flatMap { row -> [ChatToolRow.State] in
            guard case let .work(work) = row.content else { return [] }
            return work.items.compactMap { if case let .tool(tool) = $0 { tool.state } else { nil } }
        }
        #expect(states.last == .waiting)
        model.stop()
    }

    /// A newer message can be stored while the turn of an earlier one still runs.
    @Test func theTurnAnswersTheMessageThatItNames() async {
        let fixture = ChatFixture.named("text")
        run(fixture)
        server.rows += [FakeChatBackend.message(150, "user", "And this?")]
        let model = model()
        model.start()
        await chatEventually("done") { !model.state.isWorking && model.state.phase == .ready }
        #expect(texts(model) == wholeTexts(fixture))
        end(fixture)
        server.rows += [FakeChatBackend.message(150, "user", "And this?")]
        server.streams[0].endTurn()
        await chatEventually("both") { texts(model) == wholeTexts(fixture) + ["And this?"] }
        #expect(ending(model) == .unanswered)
        model.stop()
    }

    /// The load of `start` did not begin yet when the next one is asked for.
    @Test func aDroppedLoadDoesNotTakeThePlaceOfTheNextOne() async {
        server.rows = FakeChatBackend.turns(1)
        let model = model()
        model.start()
        await model.refresh()
        #expect(texts(model) == ["Question 0", "Answer 0"])
        model.stop()
        server.rows = FakeChatBackend.turns(2)
        server.version += 1
        model.start()
        await model.refresh()
        #expect(texts(model).count == 4)
        model.stop()
    }

    @Test func aLateLoadAfterStopChangesNothing() async {
        server.rows = FakeChatBackend.turns(1)
        let gate = ChatGate()
        server.beforeDetail = { _ in await gate.pass() }
        let model = model()
        model.start()
        await chatEventually("waits") { gate.isReached }
        model.stop()
        gate.open()
        await chatSettle()
        #expect(model.state.phase == .loading)
        #expect(clock.sleeps.isEmpty)
        model.start()
        await chatEventually("loaded") { texts(model) == ["Question 0", "Answer 0"] }
        model.stop()
    }
}
