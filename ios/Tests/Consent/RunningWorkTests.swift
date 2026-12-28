import Foundation
import SkynetCore
import Testing
@testable import Skynet

/// Holds the runs and chats of an account, and gives them in pages as the real routes do.
private actor WorkServer: SessionTransport {
    private let signIn = StubServer()
    var runs: [(id: String, status: String)] = []
    var chats: [(id: String, activity: String, turn: String?)] = []
    /// Ids whose stop changes nothing.
    var stubborn: Set<String> = []
    /// How many of the next lists get no answer.
    var lostLists = 0
    private(set) var stops: [String] = []
    private(set) var offsets: [String] = []
    private var isHeld = false
    private var held: [CheckedContinuation<Void, Never>] = []

    func setRuns(_ new: [(id: String, status: String)]) { runs = new }
    func setChats(_ new: [(id: String, activity: String, turn: String?)]) { chats = new }
    func setStubborn(_ new: Set<String>) { stubborn = new }
    func loseLists(_ count: Int) { lostLists = count }

    /// Keeps the first list of each load open, with the state that it read.
    func hold(_ isOn: Bool) { isHeld = isOn }
    func waitForHeld(_ count: Int) async { while held.count < count { await Task.yield() } }
    func release(_ index: Int) { held[index].resume() }

    func send(_ request: SessionRequest) async throws -> SessionResponse {
        let url = URLComponents(string: request.path)!
        let query = Dictionary(uniqueKeysWithValues: (url.queryItems ?? []).map { ($0.name, $0.value ?? "") })
        switch (request.method, url.path) {
        case ("GET", "/optimizations"):
            let rows = page(runs.filter { $0.status == query["status"] }.map { ["optimization_id": $0.id] }, query)
            if isHeld, query["status"] == "pending" { await withCheckedContinuation { held.append($0) } }
            try loseList()
            return answer(["items": rows, "total": 999])
        case ("GET", "/agent/conversations"):
            let rows = chats.map { chat -> [String: Any] in
                ["id": chat.id, "activity": chat.activity, "turn_id": chat.turn.map { $0 as Any } ?? NSNull()]
            }
            return answer(page(rows, query))
        case ("POST", "/optimizations/generalist-agent/stop"):
            let key = try JSONDecoder().decode([String: String].self, from: request.body ?? Data())["steer_key"] ?? ""
            stops.append(key)
            if !stubborn.contains(key) { chats.removeAll { $0.turn.map { "turn:\($0)" } == key } }
            return SessionResponse(status: 204, body: Data())
        case ("POST", let path) where path.hasSuffix("/cancel"):
            let id = path.split(separator: "/").map(String.init)[1]
            stops.append(id)
            if stubborn.contains(id) {
                return SessionResponse(status: 402, body: Data(#"{"detail": "Add funds"}"#.utf8))
            }
            runs.removeAll { $0.id == id }
            return answer(["optimization_id": id, "status": "cancelled"])
        default:
            return try await signIn.send(request)
        }
    }

    private func loseList() throws {
        guard lostLists > 0 else { return }
        lostLists -= 1
        throw URLError(.timedOut)
    }

    private func page(_ rows: [[String: Any]], _ query: [String: String]) -> [[String: Any]] {
        offsets.append(query["offset"] ?? "")
        return Array(rows.dropFirst(Int(query["offset"]!)!).prefix(Int(query["limit"]!)!))
    }

    private func answer(_ body: Any) -> SessionResponse {
        SessionResponse(status: 200, body: try! JSONSerialization.data(withJSONObject: body))
    }
}

@MainActor @Suite struct RunningWorkTests {
    private let server = WorkServer()

    private func model() async throws -> RunningWorkModel {
        RunningWorkModel(client: try await server.signedInClient(), pause: {})
    }

    @Test func nothingRuns() async throws {
        // A question of the agent waits for the person, and its turn is over.
        await server.setRuns([("done", "success"), ("held", "paused")])
        await server.setChats([("a", "idle", nil), ("b", "waiting", nil)])
        let model = try await model()
        #expect(model.work == nil)
        await model.load()
        #expect(model.work == RunningWork())
        await model.stop(RunningWork())
        #expect(await server.stops.isEmpty)
    }

    @Test func eachActiveRunAndTurnIsFoundAndStopped() async throws {
        await server.setRuns([("r1", "pending"), ("r2", "validating"), ("r3", "running"), ("r4", "success")])
        await server.setChats([("a", "working", "t1"), ("b", "waiting", "t2"), ("c", "idle", nil)])
        let model = try await model()
        await model.load()
        let work = try #require(model.work)
        #expect(work.runs == ["r1", "r2", "r3"])
        #expect(work.turns == [.init(chatID: "a", id: "t1"), .init(chatID: "b", id: "t2")])
        #expect(work.stoppable == work)
        await model.stop(work)
        #expect(await server.stops == ["r1", "r2", "r3", "turn:t1", "turn:t2"])
        #expect(model.work == RunningWork())
        #expect(!model.isIncomplete && !model.isStopping && model.failure == nil)
    }

    @Test func allPagesCount() async throws {
        await server.setRuns((0..<RunningWorkModel.runPage + 1).map { ("r\($0)", "running") })
        let idle = (0..<RunningWorkModel.chatPage).map { ("c\($0)", "idle", nil as String?) }
        await server.setChats(idle + [("last", "working", "t")])
        let model = try await model()
        await model.load()
        #expect(model.work?.runs.count == RunningWorkModel.runPage + 1)
        #expect(model.work?.turns == [.init(chatID: "last", id: "t")])
        #expect(await server.offsets == ["0", "0", "0", "50", "0", "100"])
    }

    @Test func aPartialFailureShowsWhatStillRunsAndARetryStopsIt() async throws {
        await server.setRuns([("r1", "running"), ("r2", "running")])
        await server.setChats([("a", "working", "t1")])
        await server.setStubborn(["r2", "turn:t1"])
        let model = try await model()
        await model.load()
        await model.stop(try #require(model.work))
        #expect(model.isIncomplete)
        #expect(model.failure == nil)
        #expect(model.work == RunningWork(runs: ["r2"], turns: [.init(chatID: "a", id: "t1")]))
        await server.setStubborn([])
        await model.stop(try #require(model.work))
        #expect(!model.isIncomplete)
        #expect(model.work == RunningWork())
    }

    @Test func workThatBeganAfterTheQuestionIsShownAndNotStopped() async throws {
        await server.setRuns([("r1", "running")])
        let model = try await model()
        await model.load()
        let asked = try #require(model.work)
        await server.setRuns([("new", "pending"), ("r1", "running")])
        await model.stop(asked)
        #expect(await server.stops == ["r1"])
        #expect(model.work?.runs == ["new"])
        #expect(!model.isIncomplete)
    }

    @Test func aTurnWithoutANameCanOnlyBeStoppedInItsChat() async throws {
        await server.setRuns([("r1", "running")])
        await server.setChats([("a", "working", nil)])
        let model = try await model()
        await model.load()
        let work = try #require(model.work)
        #expect(work.stoppable == RunningWork(runs: ["r1"]))
        await model.stop(work.stoppable)
        #expect(await server.stops == ["r1"])
        #expect(model.work == RunningWork(turns: [.init(chatID: "a", id: nil)]))
        #expect(!model.isIncomplete)
    }

    @Test func aLostListAfterTheStopIsNoSuccess() async throws {
        await server.setRuns([("r1", "running")])
        let model = try await model()
        await model.load()
        let work = try #require(model.work)
        await server.loseLists(100)
        await model.stop(work)
        #expect(model.failure == .offline)
        #expect(model.work == work)
        await server.loseLists(0)
        await model.load()
        #expect(model.work == RunningWork())
        #expect(model.failure == nil)
    }

    @Test func anOlderListDoesNotReplaceANewerOne() async throws {
        await server.setRuns([("old", "pending")])
        await server.hold(true)
        let model = try await model()
        let first = Task { await model.load() }
        await server.waitForHeld(1)
        await server.setRuns([("new", "pending")])
        let second = Task { await model.load() }
        await server.waitForHeld(2)
        await server.release(1)
        await second.value
        await server.release(0)
        await first.value
        #expect(model.work?.runs == ["new"])
    }

    @Test func aListFromBeforeTheStopDoesNotBringTheWorkBack() async throws {
        await server.setRuns([("r1", "pending")])
        let model = try await model()
        await model.load()
        await server.hold(true)
        let late = Task { await model.load() }
        await server.waitForHeld(1)
        await server.hold(false)
        await model.stop(RunningWork(runs: ["r1"]))
        #expect(model.work == RunningWork())
        await server.release(0)
        await late.value
        #expect(model.work == RunningWork())
    }
}
