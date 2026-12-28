import Foundation
import Observation
import SkynetCore

/// The work of the account that runs now, on each device and on the web.
struct RunningWork: Equatable {
    struct Turn: Hashable {
        let chatID: String
        /// Nil when the server does not name the turn. Then only the chat itself can stop it.
        let id: String?
    }

    var runs: [String] = []
    var turns: [Turn] = []

    var isEmpty: Bool { runs.isEmpty && turns.isEmpty }
    /// The part that this screen can stop.
    var stoppable: RunningWork { RunningWork(runs: runs, turns: turns.filter { $0.id != nil }) }

    func hasAny(of other: RunningWork) -> Bool {
        !Set(runs).isDisjoint(with: other.runs) || !Set(turns).isDisjoint(with: other.turns)
    }
}

/// Finds the work that goes on after the person took the consent back, and stops it.
@MainActor @Observable
final class RunningWorkModel {
    /// A run moves only forward through them, so a run that moves while the lists load is still found.
    nonisolated static let activeStatuses = ["pending", "validating", "running"]
    /// The most rows that each route gives in one page.
    nonisolated static let runPage = 50
    nonisolated static let chatPage = 100
    /// A stop can need two seconds to reach the server copy that runs a turn.
    private static let checks = 4

    /// Nil until the first answer.
    private(set) var work: RunningWork?
    private(set) var failure: RequestFailure?
    private(set) var isStopping = false
    /// The last stop left some of its work running.
    private(set) var isIncomplete = false

    private let client: SignedInClient
    private let pause: @Sendable () async -> Void
    private var loads = AnswerOrder()
    /// Goes up when a stop starts and when it ends. A load that a stop overlaps can hold the state before it.
    private var changes = 0

    init(
        client: SignedInClient,
        pause: @escaping @Sendable () async -> Void = { try? await Task.sleep(for: .seconds(1)) }
    ) {
        self.client = client
        self.pause = pause
    }

    func load() async {
        let number = loads.start()
        let change = changes
        failure = nil
        do {
            let new = try await read()
            guard !isStopping, change == changes, loads.accepts(number) else { return }
            work = new
            failure = nil
            isIncomplete = false
        } catch {
            if Task.isCancelled || isStopping || change != changes || !loads.accepts(number) { return }
            failure = RequestFailure(thrown: error)
        }
    }

    /// Stops the work that the confirmation named, and nothing that began after it.
    func stop(_ target: RunningWork) async {
        guard !isStopping, !target.isEmpty else { return }
        isStopping = true
        changes += 1
        failure = nil
        isIncomplete = false
        for id in target.runs { await send(.cancelRun(id)) }
        for id in target.turns.compactMap(\.id) { await send(.stopTurn(id)) }
        await check(target)
        changes += 1
        isStopping = false
    }

    /// Reads the lists again: only they tell what really ended.
    private func check(_ target: RunningWork) async {
        for attempt in 1...Self.checks {
            do {
                let now = try await read()
                work = now
                failure = nil
                isIncomplete = now.hasAny(of: target)
                guard isIncomplete else { return }
            } catch {
                // Nobody knows what ended, so the last list stays with the failure.
                failure = RequestFailure(thrown: error)
            }
            if attempt < Self.checks { await pause() }
        }
    }

    /// A refusal or a lost answer changes nothing here. The run can have ended by itself, and `check` finds the rest.
    private func send(_ request: SessionRequest) async {
        _ = try? await client.send(request)
    }

    private func read() async throws -> RunningWork {
        var work = RunningWork()
        for status in Self.activeStatuses {
            let page: [WorkRunPage.Run] = try await all(Self.runPage) { limit, offset in
                try await decode(WorkRunPage.self, .runs(status: status, limit: limit, offset: offset)).items
            }
            for run in page where !work.runs.contains(run.id) { work.runs.append(run.id) }
        }
        let chats: [ChatRowAnswer] = try await all(Self.chatPage) { limit, offset in
            try await decode([ChatRowAnswer].self, .chats(limit: limit, offset: offset))
        }
        // "waiting" without a turn is a question of the agent: that turn is over.
        for chat in chats where chat.turnID != nil || chat.activity == "working" {
            let turn = RunningWork.Turn(chatID: chat.id, id: chat.turnID)
            if !work.turns.contains(turn) { work.turns.append(turn) }
        }
        return work
    }

    private func all<Row>(_ limit: Int, _ page: (Int, Int) async throws -> [Row]) async throws -> [Row] {
        var rows: [Row] = []
        while true {
            let next = try await page(limit, rows.count)
            rows += next
            if next.count < limit { return rows }
        }
    }

    private func decode<Answer: Decodable>(_ type: Answer.Type, _ request: SessionRequest) async throws -> Answer {
        let response = try await client.send(request)
        guard response.status == 200 else { throw RequestFailure(response) }
        return try JSONDecoder().decode(type, from: response.body)
    }
}
