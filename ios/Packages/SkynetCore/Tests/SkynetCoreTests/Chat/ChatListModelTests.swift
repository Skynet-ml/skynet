import Foundation
import Testing

@testable import SkynetCore

@MainActor
struct ChatListModelTests {
    let server = FakeChatBackend()
    let clock = FakeChatClock()
    let model: ChatListModel

    init() {
        let client = ChatHistoryClient(host: URL(string: "https://api.example.com")!, sender: server)
        model = ChatListModel(client: client, pace: clock.pace)
    }

    private var ids: [String] { model.state.chats.map(\.id) }

    @Test(arguments: [1, 5, 40])
    func pagesHaveNoRepeatWhenNewChatsArrive(_ count: Int) async {
        server.chats = (0..<95).map { "c\($0)" }
        await model.refresh()
        #expect(server.requests == ["GET /agent/conversations?previews=false&limit=31&offset=0"])
        server.chats.insert(contentsOf: (0..<count).map { "new\($0)" }, at: 0)
        while !model.state.hasAllChats {
            model.loadMore()
            await chatEventually("load ends") { !model.state.isLoading }
        }
        #expect(ids.filter { $0.hasPrefix("c") } == (0..<95).map { "c\($0)" })
        #expect(Set(ids).count == ids.count)
    }

    @Test func aDeletedChatMakesNoGap() async {
        server.chats = (0..<80).map { "c\($0)" }
        await model.refresh()
        server.chats.removeFirst(3)
        model.loadMore()
        await chatEventually("more") { !model.state.isLoading && model.state.chats.count > 31 }
        #expect(ids == (3..<(3 + ids.count)).map { "c\($0)" })
    }

    @Test func theMarkOfAChatFollowsTheServer() async {
        server.chats = ["a", "b", "c"]
        server.activity = ["b": "working", "c": "x_new"]
        model.start()
        await chatEventually("loaded") { model.state.phase == .ready && !model.state.isLoading }
        #expect(model.state.chats.map(\.activity) == [.idle, .working, .idle])
        server.activity["b"] = "waiting"
        await chatEventually("sleeps") { clock.sleeping == [15] }
        clock.wake()
        await chatEventually("new mark") { model.state.chats[1].activity == .waiting }
        model.stop()
        let count = server.requests.count
        clock.wake()
        await chatSettle()
        #expect(server.requests.count == count)
    }

    /// The quiet read of an empty list is no first load. The person keeps seeing "No chats".
    @Test func aQuietReadKeepsTheEmptyListOnTheScreen() async {
        model.start()
        await chatEventually("empty") { model.state.content == .empty && !model.state.isLoading }
        var seen: [ChatListModel.State.Content] = []
        model.onChange = { seen.append($0.content) }
        await chatEventually("sleeps") { clock.sleeping == [15] }
        clock.wake()
        await chatEventually("read again") { clock.sleeps == [15, 15] }
        #expect(!seen.isEmpty && seen.allSatisfy { $0 == .empty })
        await model.refresh()
        #expect(seen.allSatisfy { $0 == .empty })

        // A new search has no answer yet, and its own quiet read keeps its answer.
        model.setSearch("x")
        #expect(model.state.content == .loading)
        await chatEventually("waits for the last key") { clock.sleeping == [0.3] }
        clock.wake()
        await chatEventually("no match") { model.state.content == .noMatch }
        seen = []
        await model.refresh()
        #expect(!seen.isEmpty && seen.allSatisfy { $0 == .noMatch })
        model.stop()
    }

    @Test func aSearchGoesToTheServerAndWaitsForTheLastKey() async {
        server.chats = ["a", "b"]
        server.titles = ["b": "C++ & tests"]
        await model.refresh()
        model.setSearch("C")
        model.setSearch("C++ &")
        await chatEventually("the last key waits") { clock.sleeping == [0.3] }
        clock.wake()
        await chatEventually("found") { ids == ["b"] }
        #expect(server.requests.last == "GET /agent/conversations?q=C%2B%2B%20%26&previews=false&limit=31&offset=0")
        #expect(server.requests.count == 2)
    }

    /// "e" and its accent are one character for Swift, and two for the server.
    @Test(arguments: [String(repeating: "x", count: 201), String(repeating: "e\u{301}", count: 101)])
    func aLongSearchStaysInsideTheServersLimit(_ text: String) async throws {
        server.chats = ["a", "b"]
        await model.refresh()
        model.setSearch(" \(text)")
        await chatEventually("waits") { clock.sleeping == [0.3] }
        clock.wake()
        await chatEventually("load ends") { !model.state.isLoading }
        let query = try #require(URLComponents(string: String(server.requests.last!.dropFirst(4)))?.queryItems)
        let sent = try #require(query.first { $0.name == "q" }?.value)
        #expect(Array(sent.unicodeScalars) == Array(text.unicodeScalars.prefix(200)))
        #expect(model.state.phase == .ready)
        #expect(ids.isEmpty)
    }

    @Test func aFailedSearchDoesNotShowTheRowsOfTheOldOne() async {
        server.chats = ["a", "b"]
        await model.refresh()
        server.isOnline = false
        model.setSearch("Chat b")
        await chatEventually("waits") { clock.sleeping == [0.3] }
        clock.wake()
        await chatEventually("failed") { !model.state.isLoading }
        #expect(ids.isEmpty)
        #expect(model.state.phase == .failed(.unreachable))
        server.isOnline = true
        await model.refresh()
        #expect(ids == ["b"])
        #expect(model.state.phase == .ready)
        // These rows are the result of this search, so a later failure keeps them.
        server.isOnline = false
        await model.refresh()
        #expect(ids == ["b"])
        #expect(model.state.phase == .ready)
    }

    @Test func aLateAnswerOfAnOldSearchIsDropped() async {
        server.chats = ["a", "b"]
        let gate = ChatGate()
        server.beforeList = { query in if query["q"] == nil { await gate.pass() } }
        model.start()
        await chatEventually("first request") { gate.isReached }
        model.setSearch("Chat b")
        await chatEventually("waits") { clock.sleeping == [0.3] }
        clock.wake()
        await chatEventually("found") { ids == ["b"] }
        gate.open()
        await chatSettle()
        #expect(ids == ["b"])
    }

    @Test func aRenameShowsAndALateListDoesNotUndoIt() async {
        server.chats = ["a", "b"]
        await model.refresh()
        let gate = ChatGate()
        server.beforeList = { _ in await gate.pass() }
        let read = Task { await model.refresh() }
        await chatEventually("read waits") { gate.isReached }
        server.beforeList = { _ in }
        await model.rename(model.state.chats[0], to: "  New name \n")
        gate.open()
        await read.value
        await chatSettle()
        #expect(model.state.chats[0].title == "New name")
        #expect(server.bodies == [.object(["title": .string("New name")])])
        #expect(model.state.busyChatIDs.isEmpty)
        await model.rename(model.state.chats[0], to: "   ")
        #expect(server.bodies.count == 1)
    }

    @Test func aFailedRenameSaysSoAndKeepsTheTitle() async {
        server.chats = ["a"]
        await model.refresh()
        server.changeStatus = 500
        await model.rename(model.state.chats[0], to: "New")
        #expect(model.state.chats[0].title == "Chat a")
        #expect(
            model.state.notice
                == ChatListNotice(chatID: "a", action: .rename, failure: .refused(status: 500, code: "x")))
    }

    @Test func aDeleteNeedsAConfirmation() async {
        server.chats = ["a", "b"]
        await model.refresh()
        model.askToDelete(model.state.chats[0])
        model.dismissPrompt()
        await model.confirmDelete()
        #expect(server.chats == ["a", "b"])
        model.askToDelete(model.state.chats[0])
        await model.confirmDelete()
        #expect(ids == ["b"])
        #expect(server.requests.contains("DELETE /agent/conversations/a"))
        // Another device was faster.
        server.changeStatus = 404
        server.chats = []
        model.askToDelete(model.state.chats[0])
        await model.confirmDelete()
        #expect(ids.isEmpty)
        #expect(model.state.notice == nil)
    }

    @Test func offlineKeepsTheChats() async {
        server.isOnline = false
        await model.refresh()
        #expect(model.state.phase == .failed(.unreachable))
        server.isOnline = true
        server.chats = ["a"]
        await model.refresh()
        #expect(model.state.phase == .ready)
        server.isOnline = false
        await model.refresh()
        #expect(ids == ["a"])
        #expect(model.state.isOffline)
        #expect(model.state.phase == .ready)
    }

    // MARK: Two changes at the same time

    @Test(arguments: [true, false])
    func aChangeOfOneChatDoesNotDropTheChangeOfAnother(renameIsFirst: Bool) async {
        server.chats = ["a", "b", "c"]
        await model.refresh()
        let (a, b) = (model.state.chats[0], model.state.chats[1])
        let gate = ChatGate()
        let slow = renameIsFirst ? "PATCH" : "DELETE"
        server.beforeChange = { method, _ in if method == slow { await gate.pass() } }
        let changes = [{ await model.rename(a, to: "New") }, { await model.confirmDelete(b) }]
        let first = Task { await changes[renameIsFirst ? 0 : 1]() }
        await chatEventually("first change waits") { gate.isReached }
        #expect(model.state.busyChatIDs == [renameIsFirst ? "a" : "b"])
        await changes[renameIsFirst ? 1 : 0]()
        #expect(model.state.busyChatIDs == [renameIsFirst ? "a" : "b"])
        gate.open()
        await first.value
        #expect(ids == ["a", "c"])
        #expect(model.state.chats[0].title == "New")
        #expect(model.state.busyChatIDs.isEmpty)
        #expect(model.state.notice == nil)
    }

    @Test func twoChangesOfOneChatHappenInOrder() async {
        server.chats = ["a", "b"]
        await model.refresh()
        let a = model.state.chats[0]
        let gate = ChatGate()
        server.beforeChange = { method, _ in if method == "PATCH" { await gate.pass() } }
        let rename = Task { await model.rename(a, to: "New") }
        await chatEventually("rename waits") { gate.isReached }
        let delete = Task { await model.confirmDelete(a) }
        await chatSettle()
        #expect(!server.requests.contains { $0.hasPrefix("DELETE") })
        gate.open()
        await rename.value
        await delete.value
        #expect(ids == ["b"])
        #expect(model.state.busyChatIDs.isEmpty)
    }

    @Test func eachChangeThatFailsSaysSo() async {
        server.chats = ["a", "b"]
        await model.refresh()
        server.changeStatus = 500
        let (a, b) = (model.state.chats[0], model.state.chats[1])
        async let rename: Void = model.rename(a, to: "New")
        async let delete: Void = model.confirmDelete(b)
        _ = await (rename, delete)
        var failed: Set<String> = []
        while let notice = model.state.notice, failed.count < 3 {
            failed.insert(notice.chatID)
            model.dismissNotice()
        }
        #expect(failed == ["a", "b"])
    }

    // MARK: A failed older page

    @Test func aFailedOlderPageWaitsForThePerson() async {
        server.chats = (0..<80).map { "c\($0)" }
        model.start()
        await chatEventually("first page") { model.state.phase == .ready && !model.state.isLoading }
        let count = model.state.chats.count
        server.isOnline = false
        model.loadMore(automatic: true)
        await chatEventually("failed") { model.state.olderFailed && !model.state.isLoading }
        let requests = server.requests.count
        model.loadMore(automatic: true)
        await chatSettle()
        #expect(server.requests.count == requests)

        // The quiet read of the head works again. It is not the person, so it allows nothing.
        server.isOnline = true
        await chatEventually("waits for the quiet read") { clock.sleeping == [15] }
        clock.wake()
        await chatEventually("quiet read") { model.state.failure == nil && !model.state.isLoading }
        #expect(model.state.olderFailed)

        model.loadMore()
        #expect(!model.state.olderFailed)
        await chatEventually("older page") { model.state.chats.count > count }
        model.stop()
    }

    @Test(arguments: [false, true])
    func aRefreshOrTheNetworkAllowsTheOlderPageAgain(isNetwork: Bool) async {
        server.chats = (0..<80).map { "c\($0)" }
        model.start()
        await chatEventually("first page") { model.state.phase == .ready && !model.state.isLoading }
        server.isOnline = false
        model.loadMore(automatic: true)
        await chatEventually("failed") { model.state.olderFailed }
        await model.refresh()
        #expect(model.state.olderFailed)
        server.isOnline = true
        if isNetwork {
            model.networkChanged(isOnline: false)
            model.networkChanged(isOnline: true)
        } else {
            await model.refresh()
        }
        await chatEventually("allowed") { !model.state.olderFailed && !model.state.isLoading }
        model.stop()
    }

    @Test func anOlderPageGoesOnAfterTheBackground() async {
        server.chats = (0..<80).map { "c\($0)" }
        model.start()
        await chatEventually("first page") { model.state.phase == .ready && !model.state.isLoading }
        let count = model.state.chats.count
        let gate = ChatGate()
        server.beforeList = { query in if query["offset"] != "0" { await gate.pass() } }
        model.loadMore(automatic: true)
        await chatEventually("asked") { gate.isReached }
        // The row stays on the screen, so it does not ask a second time.
        model.stop()
        gate.open()
        model.start()
        // The reload can bring one row more by itself.
        await chatEventually("older page") { model.state.chats.count > count + 1 }
        model.stop()
    }

    // MARK: Long lists

    private static let time = Date(timeIntervalSince1970: 1_798_300_000)

    /// Loads all chats, as a person who scrolls to the end.
    private func longList(_ count: Int, pinned: Int = 0) async {
        server.chats = (0..<count).map { "c\($0)" }
        server.pinned = Set((0..<pinned).map { "c\($0)" })
        for number in 0..<count { server.updatedAt["c\(number)"] = Self.time.addingTimeInterval(-Double(number)) }
        model.start()
        await chatEventually("first page") { model.state.phase == .ready && !model.state.isLoading }
        while !model.state.hasAllChats {
            model.loadMore()
            await chatEventually("page") { !model.state.isLoading }
        }
        #expect(ids == server.sortedChats)
    }

    private func touch(_ id: String, _ seconds: Double) {
        server.updatedAt[id] = Self.time.addingTimeInterval(seconds)
    }

    /// Lets the quiet wait end, and returns how many requests the poll made.
    private func poll() async -> Int {
        await chatEventually("waits") { clock.isSleeping && !model.state.isLoading }
        let count = server.requests.count
        clock.wake()
        await chatEventually("poll") { server.requests.count > count }
        await chatEventually("waits again") { clock.isSleeping && !model.state.isLoading }
        return server.requests.count - count
    }

    @Test func aPollOfALongListReadsOnlyItsHead() async {
        await longList(500)
        server.chats.append("new")
        touch("new", 1)
        // An old chat got a message and works now.
        touch("c400", 2)
        server.activity["c400"] = "working"
        #expect(await poll() == 1)
        #expect(ids.prefix(3) == ["c400", "new", "c0"])
        #expect(ids == server.sortedChats)
        #expect(model.state.chats[0].activity == .working)
        #expect(model.state.hasAllChats)
        #expect(await poll() == 1)
        #expect(ids == server.sortedChats)
        model.stop()
    }

    @Test func aMarkOfAnOldChatFollowsTheServerWithOneRequestMore() async {
        server.activity = ["c300": "working", "c450": "waiting"]
        await longList(500)
        server.activity = [:]
        #expect(await poll() <= 2)
        #expect(await poll() <= 2)
        #expect(model.state.chats.allSatisfy { $0.activity == .idle })
        #expect(await poll() == 1)
        #expect(ids == server.sortedChats)
        model.stop()
    }

    /// Two older chats wait for the person for a long time. They must not hold back the check of a third one.
    @Test func eachOldChatWithAMarkGetsItsTurn() async {
        server.activity = ["c200": "waiting", "c201": "waiting", "c400": "working"]
        await longList(500)
        server.activity["c400"] = nil
        for _ in 0..<3 { #expect(await poll() <= 2) }
        #expect(model.state.chats[400].activity == .idle)
        server.activity["c200"] = nil
        for _ in 0..<2 { #expect(await poll() <= 2) }
        #expect(model.state.chats.filter { $0.activity != .idle }.map(\.id) == ["c201"])
        model.stop()
    }

    @Test func aPinChangesTheOrderWithNoGapAndNoRepeat() async {
        await longList(300, pinned: 3)
        server.pinned = ["c0", "c2", "c250"]
        _ = await poll()
        #expect(ids == server.sortedChats)
        #expect(model.state.chats.filter(\.isPinned).map(\.id) == ["c0", "c2", "c250"])
        // The time of this one puts it on an older page after it loses its pin.
        server.pinned = ["c0", "c2"]
        _ = await poll()
        #expect(ids == server.sortedChats)
        #expect(!model.state.chats[250].isPinned)
        model.stop()
    }

    @Test func aNewChatBelowManyPinnedOnesShows() async {
        await longList(300, pinned: 120)
        server.chats.append("new")
        touch("new", 1)
        #expect(await poll() <= 4)
        #expect(ids[120] == "new")
        #expect(ids == server.sortedChats)
        model.stop()
    }

    @Test func manyNewChatsStartTheListAgain() async {
        await longList(300)
        for number in 0..<80 {
            server.chats.append("new\(number)")
            touch("new\(number)", Double(number + 1))
        }
        #expect(await poll() == 1)
        #expect(ids == Array(server.sortedChats.prefix(ids.count)))
        #expect(!model.state.hasAllChats)
        while !model.state.hasAllChats {
            model.loadMore()
            await chatEventually("page") { !model.state.isLoading }
        }
        #expect(ids == server.sortedChats)
        model.stop()
    }

    @Test func aChatThatIsDeletedElsewhereGoesAwayAtTheNextRefresh() async {
        await longList(300)
        server.chats.removeAll { $0 == "c2" || $0 == "c200" }
        _ = await poll()
        #expect(!ids.contains("c2"))
        #expect(ids.contains("c200"))
        await model.refresh()
        while !model.state.hasAllChats {
            model.loadMore()
            await chatEventually("page") { !model.state.isLoading }
        }
        #expect(ids == server.sortedChats)
        model.stop()
    }

    @Test func anOldChatThatThePersonDeletesOrRenamesStaysSo() async {
        await longList(300)
        await model.confirmDelete(model.state.chats[200])
        await model.rename(model.state.chats[250], to: "New")
        _ = await poll()
        #expect(ids == server.sortedChats)
        #expect(model.state.chats[250].title == "New")
        model.stop()
    }

    @Test func aPollOfASearchReadsOnePageAndKeepsTheOrder() async {
        await longList(300)
        model.setSearch("Chat")
        await chatEventually("key wait") { clock.sleeping == [0.3] }
        clock.wake()
        await chatEventually("found") { !model.state.isLoading }
        while !model.state.hasAllChats {
            model.loadMore()
            await chatEventually("page") { !model.state.isLoading }
        }
        let before = ids
        touch("c5", 9)
        server.activity["c5"] = "waiting"
        #expect(await poll() == 1)
        #expect(ids == before)
        #expect(model.state.chats[5].activity == .waiting)
        model.stop()
    }

    @Test func aListThatIsNotOnTheScreenDoesNotPoll() async {
        await longList(40)
        model.stop()
        // A change that ends late, and a refresh, must not start the poll again.
        await model.rename(model.state.chats[0], to: "New")
        await model.refresh()
        await chatSettle()
        #expect(!clock.isSleeping)
        let count = server.requests.count
        clock.wake()
        await chatSettle()
        #expect(server.requests.count == count)
    }

    @Test func anOpenChatThatIsNotOnTheScreenDoesNotPoll() async {
        server.rows = FakeChatBackend.turns(2)
        let chat = ChatModel(source: server.source, pace: clock.pace)
        chat.start()
        await chatEventually("waits") { chat.state.phase == .ready && clock.isSleeping }
        let first = server.requests.count
        clock.wake()
        await chatEventually("small poll") { server.requests.count == first + 1 }
        #expect(server.requests.last?.contains("limit=1") == true)
        await chatEventually("waits again") { clock.isSleeping }
        chat.stop()
        await chatEventually("the wait ends") { !clock.isSleeping }
        await chat.refresh()
        let count = server.requests.count
        clock.wake()
        await chatSettle()
        #expect(server.requests.count == count)
        #expect(!clock.isSleeping)
    }
}
