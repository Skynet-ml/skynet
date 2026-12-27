import Foundation
import Testing

@testable import SkynetCore

struct RunTextTests {
    private let english = Locale(identifier: "en_US")

    private func detail(_ fields: String, hasScore: Bool = false) throws -> RunDetail {
        var run = try #require(RunDetail(runsJSON(#"{"optimization_id":"r",\#(fields)}"#)))
        if hasScore {
            run.progress = [RunProgressRow(runsJSON(#"{"event":"candidate","metrics":{"candidate_id":"0","score":1}}"#))]
        }
        return run
    }

    static let reasons: [(String, RunReason?)] = [
        (#""status":"failed","message":"Add funds for $5""#, .failedEarly),
        (#""status":"failed","stop_reason":"interrupted""#, .interrupted),
        (#""status":"failed","recovery":{"state":"interrupted"}"#, .interrupted),
        (#""status":"stopped","stop_reason":"budget_reached""#, .limitReached),
        (#""status":"stopped","stop_reason":"budget_reached","execution_budget":{"total_cents":1,"uncapped":true}"#, .balanceEmpty),
        (#""status":"stopped","stop_reason":"budget_reached","terminal_evidence":{"stop_cause":"sandbox_traffic"}"#, .networkLimit),
        (#""status":"stopped","stop_reason":"budget_reached","terminal_evidence":{"stop_cause":"sandbox_traffic_unmeasured"}"#, .networkUnknown),
        (#""status":"stopped","stop_reason":"other""#, nil),
        (#""status":"paused","stop_reason":"budget_projected""#, .beforeLimit),
        (#""status":"paused""#, nil),
        (#""status":"running""#, nil),
        (#""status":"running","recovery":{"state":"recovering"}"#, .recovering),
        (#""status":"success","recovery":{"state":"recovered"}"#, nil),
        (#""status":"cancelled","recovery":{"state":"interrupted"}"#, nil),
    ]

    @Test(arguments: reasons)
    func whyARunStopped(fields: String, reason: RunReason?) throws {
        #expect(try detail(fields).reason == reason)
    }

    @Test func aFailureAfterAScoreSaysSo() throws {
        #expect(try detail(#""status":"failed""#, hasScore: true).reason == .failed)
    }

    @Test func eachStateHasAGroupAndAText() {
        #expect(RunStatus.known.map(\.group) == [.active, .active, .active, .paused, .ended, .ended, .ended, .ended])
        #expect(RunStatus("hibernating").textKey == "mobile.runs.status.unknown")
        #expect(RunStatus("hibernating").group == .active)
    }

    @Test func aRefusalNeverUsesTheServersText() {
        let failure = RunFailure(status: 402, body: Data(#"{"code":"billing.insufficient_funds","detail":"Add funds"}"#.utf8))
        #expect(RunControlProblem(failure).textKey == "mobile.runs.problem.balance")
        #expect(RunControlProblem.other(status: 503).textKey == "errors.server")
        #expect([401, 403, 404, 418, 429].map { RunFailure.refused(status: $0, code: nil).textKey } == [
            "errors.session_expired", "errors.forbidden", "errors.not_found", "errors.generic", "errors.rate_limit",
        ])
    }

    @Test func whatAFileThatDoesNotShowSays() {
        let contents: [RunFileContent] = [.text("x"), .text(""), .binary, .tooLarge, .missing, .changeDoesNotFit]
        #expect(contents.map(\.textKey) == [
            nil, "mobile.runs.file.empty", "mobile.content.diff.binary", "mobile.runs.file.too_large",
            "mobile.runs.file.missing", "mobile.runs.file.no_fit",
        ])
        let closed = RunFailure.refused(status: 403, code: "auth.phone_route_not_allowed")
        #expect(closed.fileListTextKey == "mobile.runs.files.closed" && !closed.canRetry)
        #expect(closed.fileTextKey == "mobile.runs.file.closed")
        #expect(RunFailure.unreachable.fileTextKey == "errors.network" && RunFailure.unreachable.canRetry)
        #expect(RunFailure.unreadable.fileListTextKey == "errors.generic")
    }

    static let languages = [
        ("app/main.py", "py"), ("Dockerfile", "dockerfile"), ("a/Makefile", "makefile"), ("x.TSX", "tsx"),
        ("README", ""), (".gitignore", ""), ("a.b/c", ""), ("x.", ""), ("odd.a`b", ""), ("odd.a b", ""),
    ]

    @Test(arguments: languages) func theLanguageOfAFile(path: String, language: String) {
        #expect(RunFiles.File(path: path, change: nil).language == language)
    }

    @Test func noTextOfAFileEndsItsCodeBlock() {
        let file = RunFiles.File(path: "a.md", change: nil)
        #expect(file.codeBlock("x\n") == "```md\nx\n")
        #expect(file.codeBlock("````\nx\n````\n`") == "`````md\n````\nx\n````\n`")
    }

    @Test func theBestVersionPart() throws {
        #expect(try detail(#""status":"running""#).bestTextKey == "mobile.runs.best.not_yet")
        #expect(try detail(#""status":"failed""#).bestTextKey == "mobile.runs.best.none")
        #expect(
            try detail(#""status":"success","blackbox_result":{"best_candidate":""}"#).bestTextKey
                == "mobile.runs.best.start")
        #expect(try detail(#""status":"success","blackbox_result":{"best_candidate":"x"}"#).bestTextKey == nil)
    }

    @Test func aRunThatWorksGetsOlder() throws {
        let load = Date(timeIntervalSince1970: 100)
        let later = Date(timeIntervalSince1970: 160)
        let started = #""started_at":"2026-12-27T10:00:00Z","elapsed_seconds":30"#
        #expect(try detail(#""status":"running",\#(started)"#).workSeconds(loadedAt: load, now: later) == 90)
        #expect(try detail(#""status":"paused",\#(started)"#).workSeconds(loadedAt: load, now: later) == 30)
        #expect(try detail(#""status":"pending","elapsed_seconds":30"#).workSeconds(loadedAt: load, now: later) == 30)
        #expect(try detail(#""status":"running""#).workSeconds(loadedAt: load, now: later) == nil)
    }

    @Test func costsWithNoModelHaveAText() throws {
        let rows = ["sandbox", "setup", "rounding", "new_role"].map { #"{"role":"\#($0)","calls":1}"# }
        let usage = try RunUsage(runsJSON(#"{"rows":[\#(rows.joined(separator: ",")),{"role":"task","model":"m/a"}]}"#))
        let keys = usage.groups(by: .model).map(\.textKey)
        #expect(Set(keys) == [
            nil, "mobile.runs.usage.other", "mobile.runs.usage.sandbox", "mobile.runs.usage.setup",
            "mobile.runs.usage.rounding",
        ])
    }

    // MARK: Numbers

    @Test func theBudgetBar() throws {
        func share(_ fields: String) throws -> Double? {
            try #require(RunBudget(runsJSON(#"{"run_spent_cents":"30","reserved_cents":"20","job_id":"j",\#(fields)}"#))).usedShare
        }
        #expect(try share(#""total_cents":100"#) == 0.5)
        #expect(try share(#""total_cents":40"#) == 1)
        #expect(try share(#""total_cents":0"#) == nil)
        #expect(try share(#""total_cents":100,"uncapped":true"#) == nil)
    }

    @Test func moneyKeepsATinyAmount() {
        #expect(RunNumbers.money(Decimal(string: "120.5")!, locale: english) == "$1.21")
        #expect(RunNumbers.money(0, locale: english) == "$0.00")
        #expect(RunNumbers.money(Decimal(string: "0.25")!, locale: english) == "$0.0025")
    }

    @Test func timeHasTwoUnits() {
        #expect(RunNumbers.time(3_725, locale: english) == "1 hr, 2 min")
        #expect(RunNumbers.time(-3, locale: english) == "0 sec")
    }

    static let scores: [([Double], Int)] = [
        ([0.5, 0.8, 0.3], 1), ([1, 3, 2], 0), ([0.123456, 0.5], 4), ([0.12345, 0.12347], 5), ([0.00001], 5),
        ([0.1 + 0.2, 0.3], 1), ([], 0),
    ]

    @Test(arguments: scores)
    func scoresOfOneRunHaveTheSameDigits(values: [Double], digits: Int) {
        #expect(RunScoreText.digits(values) == digits)
    }

    @Test func scoreText() {
        let text = RunScoreText(
            RunScores(start: 0.5, now: 0.75, improvement: 0.25, lowerIsBetter: false), locale: english)
        #expect([text.start, text.now, text.change] == ["0.50", "0.75", "+0.25"])
        let worse = RunScoreText(
            RunScores(start: 5, now: nil, improvement: -0.0, lowerIsBetter: false), locale: english)
        #expect([worse.start, worse.now, worse.change] == ["5", nil, "+0"])
    }
}

@MainActor
struct RunListContentTests {
    let server = FakeRunsServer()

    private func model(_ table: RunsFakeTable) -> RunListModel {
        server.answer = { table.answer($0) }
        return RunListModel(connection: server, me: "dana", pace: RunsFakeClock().pace)
    }

    @Test func theListGroupsByState() async {
        let table = RunsFakeTable(4)
        table.rows[1].status = "running"
        table.rows[2].status = "paused"
        let model = model(table)
        #expect(model.state.content == .loading)
        await model.refresh()
        guard case .runs(let sections) = model.state.content else {
            Issue.record("no runs")
            return
        }
        #expect(sections.map(\.group) == [.active, .paused, .ended])
        #expect(sections.map { $0.runs.map(\.id) } == [["r1"], ["r2"], ["r0", "r3"]])
    }

    @Test func anEmptyListSaysWhy() async {
        let model = model(RunsFakeTable(0))
        await model.refresh()
        #expect(model.state.content == .noRuns)
        model.setSearch("x")
        #expect(model.state.content == .noRuns)

        let full = self.model(RunsFakeTable(2))
        await full.refresh()
        full.setSearch("nothing")
        #expect(full.state.content == .noMatch)
        full.setSearch("")
        full.setFilter(.failed)
        await runsEventually("filtered") { full.state.content == .noMatch }
    }

    @Test func aFailedFirstLoadShowsItsReason() async {
        server.answer = { _ in .error(500, "x") }
        let model = RunListModel(connection: server, me: "dana", pace: RunsFakeClock().pace)
        await model.refresh()
        #expect(model.state.content == .failed(.refused(status: 500, code: "x")))
        #expect(model.state.staleTextKey == nil)
    }

    @Test func onlyTheShellSaysThatThePhoneIsOffline() async {
        let table = RunsFakeTable(1)
        let model = model(table)
        await model.refresh()
        table.isOnline = false
        await model.refresh()
        #expect(model.state.staleTextKey == "errors.network")
        model.networkChanged(isOnline: false)
        #expect(model.state.staleTextKey == nil)
        #expect(model.state.runs.count == 1)
        table.isOnline = true
        model.networkChanged(isOnline: true)
        #expect(model.state.staleTextKey == nil)
    }
}
