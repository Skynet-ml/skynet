import Foundation
import Testing

@testable import SkynetCore

struct RunDecodingTests {
    private func summary(_ fields: String) throws -> RunSummary {
        try #require(RunSummary(runsJSON(#"{"optimization_id":"r",\#(fields)}"#)))
    }

    private func detail(_ fields: String) throws -> RunDetail {
        try #require(RunDetail(runsJSON(#"{"optimization_id":"r",\#(fields)}"#)))
    }

    // MARK: Server fixtures

    @Test func listRow() throws {
        let page = try RunPage(runsJSON(RunFixtures.list), offset: 0)
        let run = try #require(page.rows.first ?? nil)
        #expect(page.total == 1)
        #expect(run.name == "Faster parser")
        #expect(run.status == .success)
        #expect(run.scores == RunScores(start: 0.5, now: 0.8, improvement: 0.3, lowerIsBetter: false))
        let created = try #require(run.createdAt)
        #expect(abs(created.timeIntervalSince1970 - 1_798_365_600.123456) < 0.0001)
    }

    @Test func detailPage() throws {
        let answer = try RunDetailAnswer(runsJSON(RunFixtures.detail))
        var run = answer.run
        run.progress = answer.progress
        #expect(run.points.map(\.score) == [0.5, 0.4, 0.8])
        #expect(run.points.map(\.best) == [0.5, 0.5, 0.8])
        #expect(run.points.map(\.number) == [1, 2, 3])
        #expect(run.scores?.now == 0.8)
        #expect(run.budget?.limitCents == 500)
        #expect(run.budget?.usedCents == Decimal(string: "130.5"))
        #expect(answer.log.map(\.id) == [11, 12])
        #expect(run.pullRequest == .open(url: URL(string: "https://github.com/example/repo/pull/7")!, number: 7))
        guard case .changes(let changes) = run.best else {
            Issue.record("no changes")
            return
        }
        #expect(changes.map(\.path) == ["app/main.py", "notes.md"])
        #expect(changes.map(\.kind) == [.modified, .added])
    }

    @Test func statusTick() throws {
        let tick = try #require(RunTick(runsJSON(RunFixtures.tick)))
        #expect(tick.live.status == .running)
        #expect(tick.logCount == 2)
        #expect(tick.progressCount == 3)
        #expect(tick.live.budget?.spentCents == Decimal(string: "120.5"))
    }

    @Test func logBatch() throws {
        let lines = runsJSON(RunFixtures.logs)["entries"].array.compactMap { RunLogLine($0) }
        #expect(lines.map(\.message) == ["line 11", "line 12"])
        #expect(lines.first?.level == "INFO")
        #expect(lines.first?.time != nil)
        #expect(try lines == RunDetailAnswer(runsJSON(RunFixtures.detail)).log)
    }

    @Test func usage() throws {
        let usage = try RunUsage(runsJSON(RunFixtures.usage))
        #expect(usage.usesOwnKey)
        #expect(usage.total.inputTokens == 107)
        #expect(usage.total.outputTokens == 21)
        #expect(usage.total.ownKeyCents == Decimal(string: "1.25"))
        #expect(usage.total.chargedCents > 0)
        #expect(usage.groups(by: .role).map(\.key) == ["proposer", "reflection", "sandbox"])
        #expect(usage.groups(by: .model).map(\.key) == ["m/a", "m/b", "sandbox"])
        #expect(usage.groups(by: .model).map(\.isModelWork) == [true, true, false])
    }

    @Test func ownKeyCostIsUnknownWhenOneCallHasNone() throws {
        let row = #"{"role":"task","billing":"own_key","calls":1,"own_key_cost_cents":"#
        let usage = try RunUsage(runsJSON(#"{"rows":[\#(row)2},\#(row)null}]}"#))
        #expect(usage.total.ownKeyCalls == 2)
        #expect(usage.total.ownKeyCents == nil)
    }

    @Test func candidate() throws {
        let candidate = try #require(RunCandidate(runsJSON(RunFixtures.candidates)["candidates"].array[0]))
        #expect(candidate.state == .done)
        #expect(candidate.callCount == 4)
        #expect(candidate.startedAt != nil)
    }

    // MARK: States and unknown values

    static let states: [(String, RunStatus, Bool, Bool)] = [
        ("pending", RunStatus.pending, true, false), ("validating", .validating, true, false),
        ("running", .running, true, false), ("paused", .paused, false, false), ("success", .success, false, true),
        ("failed", .failed, false, true), ("cancelled", .cancelled, false, true), ("stopped", .stopped, false, true),
        ("hibernating", .unknown("hibernating"), false, false),
    ]

    @Test(arguments: states)
    func eachState(raw: String, status: RunStatus, isActive: Bool, isFinal: Bool) throws {
        let run = try summary(#""status":"\#(raw)""#)
        #expect(run.status == status)
        #expect(run.status.rawValue == raw)
        #expect(status.isActive == isActive)
        #expect(status.isFinal == isFinal)
        #expect(try detail(#""status":"\#(raw)""#).status == status)
    }

    @Test func unknownFieldsAndChangedTypesBreakNothing() throws {
        let run = try detail(
            #""status":"running","new_field":{"a":[1]},"name":7,"created_at":"soon","execution_budget":"none","blackbox_result":[],"pausable":"yes""#
        )
        #expect(run.name == nil)
        #expect(run.createdAt == nil)
        #expect(run.budget == nil)
        #expect(run.best == .none)
        #expect(run.controls == [.cancel])
        #expect(RunCandidate(runsJSON(#"{"candidate_id":"1","state":"resting"}"#))?.state == .unknown("resting"))
    }

    @Test func oneBadListRowKeepsTheOthersAndTheCount() throws {
        let page = try RunPage(runsJSON(#"{"items":[7,{"optimization_id":"a","status":"x"}],"total":2}"#), offset: 0)
        #expect(page.rows.map { $0?.id } == [nil, "a"])
    }

    @Test func aBodyOfAnotherKindIsAnError() {
        #expect(throws: RunFailure.unreadable) { try RunPage(runsJSON(#"{"detail":"x"}"#), offset: 0) }
        #expect(throws: RunFailure.unreadable) { try RunDetailAnswer(runsJSON("[]")) }
        #expect(throws: RunFailure.unreadable) { try RunJSON(data: Data("<html>".utf8)) }
    }

    @Test func aTimeWithNoZoneIsUTC() {
        let naive = runsJSON(#"["2026-12-27T10:00:00.5","2026-12-27T12:00:00.5+02:00"]"#).array.map(\.date)
        #expect(naive[0] != nil)
        #expect(naive[0] == naive[1])
    }

    // MARK: Controls

    static let allowed: [(String, Set<RunControl>)] = [
        (#""status":"pending""#, [.cancel]),
        (#""status":"validating""#, [.cancel]),
        (#""status":"running""#, [.cancel]),
        (#""status":"running","pausable":true"#, [.cancel, .pause]),
        (#""status":"validating","pausable":true"#, [.cancel]),
        (#""status":"paused","resumable":true"#, [.cancel, .resume]),
        (#""status":"paused""#, [.cancel]),
        (#""status":"failed","resumable":true"#, [.resume]),
        (#""status":"failed""#, []),
        (#""status":"cancelled","resumable":true"#, [.resume]),
        (#""status":"success""#, []),
        (#""status":"unheard","pausable":true,"resumable":true"#, []),
    ]

    @Test(arguments: allowed)
    func controlsFollowTheServer(fields: String, controls: Set<RunControl>) throws {
        #expect(try summary(fields).controls == controls)
        #expect(try detail(fields).controls == controls)
    }

    @Test func aRunAtItsLimitResumesOnlyWithRoom() throws {
        func run(_ status: String, _ reason: String, limit: Int, projected: Int = 0) throws -> Bool {
            try detail(
                #""status":"\#(status)","stop_reason":"\#(reason)","resumable":true,"execution_budget":{"total_cents":\#(limit),"run_spent_cents":"100","reserved_cents":"0"},"terminal_evidence":{"budget_projection":{"projected_cents":\#(projected)}}"#
            ).controls.contains(.resume)
        }
        #expect(try !run("stopped", "budget_reached", limit: 100))
        #expect(try run("stopped", "budget_reached", limit: 200))
        #expect(try !run("paused", "budget_projected", limit: 200, projected: 200))
        #expect(try run("paused", "budget_projected", limit: 201, projected: 200))
    }

    // MARK: Best version

    @Test(arguments: ["running", "paused", "failed", "cancelled"])
    func aRunWithNoResultHasNoBest(status: String) throws {
        let run = try detail(#""status":"\#(status)","blackbox_result":null"#)
        #expect(run.best == .none)
        #expect(run.pullRequest == nil)
        #expect(run.scores == nil)
    }

    @Test func anEmptyPatchIsTheStartingPoint() throws {
        #expect(try detail(#""status":"success","blackbox_result":{"best_candidate":""}"#).best == .startingPoint)
    }

    @Test func aRunThatStoppedBeforeItsEvaluationHasNoBest() throws {
        let result = #""blackbox_result":{"best_candidate":"text"}"#
        #expect(try detail(#""status":"stopped","result_availability":"none",\#(result)"#).best == .none)
        #expect(try detail(#""status":"stopped","result_availability":"evaluated",\#(result)"#).best == .text("text"))
    }

    @Test func onlyAWebAddressOpensAsAPullRequest() {
        #expect(RunPullRequest(runsJSON(#"{"url":"javascript:alert(1)","number":1}"#)) == nil)
        #expect(RunPullRequest(runsJSON(#"{"url":"http://example.com","number":1}"#)) == nil)
        #expect(RunPullRequest(runsJSON(#"{"error":"no access"}"#)) == .failed)
        #expect(
            RunPullRequest(runsJSON(#"{"url":"https://example.com/c","branch":"b"}"#))
                == .branch(url: URL(string: "https://example.com/c")!, name: "b"))
    }

    // MARK: Scores

    @Test func aRunThatMinimizesImprovesDownwards() throws {
        let row = try summary(
            #""status":"success","baseline_test_metric":5,"optimized_test_metric":3,"metric_improvement":2"#)
        #expect(row.scores?.lowerIsBetter == true)

        var run = try detail(#""status":"running""#)
        run.progress = [(0, 5.0), (1, 3.0), (2, 4.0)].map {
            RunProgressRow(
                runsJSON(
                    #"{"event":"candidate","metrics":{"candidate_id":"\#($0.0)","score":\#($0.1),"direction":"minimize"}}"#
                ))
        }
        #expect(run.points.map(\.best) == [5, 3, 3])
        #expect(run.scores == RunScores(start: 5, now: 3, improvement: 2, lowerIsBetter: true))
    }

    @Test func theChartShowsTheNewestLane() {
        let rows = [("0", 1.0, 0), ("1", 9.0, 0), ("0", 2.0, 1), ("0", 7.0, 1)].map {
            RunProgressRow(
                runsJSON(#"{"event":"candidate","metrics":{"candidate_id":"\#($0.0)","score":\#($0.1),"lane_index":\#($0.2)}}"#))
        }
        #expect(RunProgressRow.points(rows, minimizes: false).map(\.score) == [2])
    }

    // MARK: Owner and refusals

    @Test func onlyThePersonsOwnRuns() {
        #expect(isOwnRun(username: "Dana ", role: nil, me: "dana"))
        #expect(isOwnRun(username: nil, role: nil, me: "dana"))
        #expect(!isOwnRun(username: "noa", role: nil, me: "dana"))
        #expect(!isOwnRun(username: "dana", role: "owner", me: "dana"))
    }

    static let refused: [(Int, String, RunControlProblem)] = [
        (409, "optimization.already_terminal", RunControlProblem.stateChanged),
        (409, "optimization.cancel_conflict", .stateChanged), (409, "optimization.pause_not_pausable", .notPausableYet),
        (409, "optimization.resume_not_resumable", .notResumable), (409, "optimization.resume_exhausted", .attemptsUsedUp),
        (409, "optimization.resume_budget_projected", .limitTooLow), (402, "billing.insufficient_funds", .balanceEmpty), (402, "budget.insufficient", .money(.notCovered)), (402, "billing.new", .money(.notCovered)),
        (403, "optimization.insufficient_role", .notAllowed), (404, "optimization.not_found", .notFound),
        (409, "optimization.new_reason", .stateChanged), (500, "x", .other(status: 500)),
    ]

    @Test(arguments: refused)
    func refusals(status: Int, code: String, problem: RunControlProblem) {
        #expect(RunControlProblem(RunFailure(status: status, body: Data(#"{"code":"\#(code)"}"#.utf8))) == problem)
    }

    @Test func requestsKeepReservedCharacters() {
        let request = RunsRequest(.get, ["optimizations", "a/b"], query: [("path", "c++/é &.py"), ("x", nil)])
        #expect(request.target == "/optimizations/a%2Fb?path=c%2B%2B%2F%C3%A9%20%26.py")
    }
}
