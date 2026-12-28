import Foundation
import Testing

@testable import SkynetCore

/// One run on the server: the detail route with its delta cursors, the controls, and the log stream.
@MainActor
final class RunsFakeRun {
    var status = "running"
    var pausable = true
    var resumable = false
    var role: String?
    var username = "dana"
    var log: [Int] = []
    var scores: [Double] = []
    var isOnline = true
    var refusal: RunsResponse?

    func detail(_ request: RunsRequest) -> RunsResponse {
        let query = URLComponents(string: request.target)!.queryItems ?? []
        func since(_ name: String, _ count: Int) -> Int {
            let value = Int(query.first { $0.name == name }?.value ?? "0")!
            return value > count ? 0 : value
        }
        let progressOffset = since("since_progress", scores.count)
        let logOffset = since("since_log", log.count)
        let progress = scores.enumerated().dropFirst(progressOffset).map {
            #"{"event":"candidate","metrics":{"candidate_id":"\#($0.offset)","score":\#($0.element)}}"#
        }
        return .ok(
            #"{"optimization_id":"run-1","status":"\#(status)","pausable":\#(pausable),"resumable":\#(resumable),"username":"\#(username)","effective_role":\#(role.map { "\"\($0)\"" } ?? "null"),"progress_events":[\#(progress.joined(separator: ","))],"progress_offset":\#(progressOffset),"logs":\#(rows(Array(log.dropFirst(logOffset)))),"logs_offset":\#(logOffset)}"#
        )
    }

    func rows(_ ids: [Int]) -> String {
        "[" + ids.map { #"{"id":\#($0),"message":"m\#($0)"}"# }.joined(separator: ",") + "]"
    }

    var tick: String {
        #"{"optimization_id":"run-1","status":"\#(status)","log_count":\#(log.count),"progress_count":\#(scores.count)}"#
    }

    func answer(_ request: RunsRequest) -> RunsResponse? {
        guard isOnline else { return nil }
        guard request.method == .post else { return detail(request) }
        if let refusal { return refusal }
        if request.target.hasSuffix("/pause") { (status, pausable, resumable) = ("paused", false, true) }
        if request.target.hasSuffix("/resume") { (status, resumable) = ("pending", false) }
        if request.target.hasSuffix("/cancel") { status = "cancelled" }
        return .ok(#"{"optimization_id":"run-1","status":"\#(status)"}"#)
    }

    /// Sends what the server's log stream sends first: each committed row after the cursor.
    func openLog(_ stream: FakeRunsServer.Stream) {
        guard stream.target.contains("/logs/stream") else { return }
        let after = URLComponents(string: stream.target)!.queryItems?.first { $0.name == "after_id" }?.value
        let ids = log.filter { $0 > Int(after ?? "0")! }.sorted()
        if !ids.isEmpty { stream.send("logs", #"{"entries":\#(rows(ids))}"#) }
    }
}

@MainActor
struct RunDetailModelTests {
    let server = FakeRunsServer()
    let clock = RunsFakeClock()
    let run = RunsFakeRun()

    private func model() -> RunDetailModel {
        server.answer = { [run] in run.answer($0) }
        server.onStream = { [run] in run.openLog($0) }
        return RunDetailModel(runID: "run-1", connection: server, me: "dana", pace: clock.pace)
    }

    private func started() async -> RunDetailModel {
        let model = model()
        model.start()
        await runsEventually("loaded") { model.state.phase == .ready && server.open("/run-1/stream").count == 1 }
        return model
    }

    private func status(_ model: RunDetailModel) -> RunStatus? { model.state.run?.status }

    // MARK: Log

    @Test func theLogContinuesAfterABackgroundPauseWithNoGapAndNoDoubleLine() async {
        run.log = Array(1...1000)
        let model = await started()
        model.setLogVisible(true)
        await runsEventually("log stream") { server.open("/logs/stream").count == 1 }
        #expect(server.streams.last?.target == "/optimizations/run-1/logs/stream?after_id=700")
        run.log += [1001, 1003]
        server.open("/logs/stream")[0].send("logs", #"{"entries":\#(run.rows([1001, 1003]))}"#)
        await runsEventually("live rows") { model.state.logLines.last?.id == 1003 }

        model.stop()
        await runsEventually("closed streams") { server.open("stream").isEmpty }
        // Row 1002 got its id before 1003, and the writer committed it only now.
        run.log += [1002, 1004, 1005]
        model.start()
        await runsEventually("log goes on") { server.open("/logs/stream").count == 1 && model.state.logLines.count == 1005 }
        #expect(model.state.logLines.map(\.id) == Array(1...1005))
    }

    @Test func aDroppedLogStreamAsksAgainFromItsLastRow() async {
        run.log = [500]
        let model = await started()
        model.setLogVisible(true)
        await runsEventually("log stream") { server.open("/logs/stream").count == 1 }
        run.log += [2000, 2002]
        server.open("/logs/stream")[0].send("logs", #"{"entries":\#(run.rows([2000, 2002]))}"#)
        await runsEventually("rows") { model.state.logLines.count == 3 }
        server.open("/logs/stream")[0].drop()
        await runsEventually("waits") { model.state.logPhase == .reconnecting && clock.sleeps == [1] }
        run.log += [2001, 2003]
        clock.wake()
        await runsEventually("connected again") { model.state.logPhase == .live && model.state.logLines.count == 5 }
        #expect(server.open("/logs/stream")[0].target.hasSuffix("after_id=1702"))
        #expect(model.state.logLines.map(\.id) == [500, 2000, 2001, 2002, 2003])
    }

    @Test func theLogStreamIsOpenOnlyWhileTheLogShows() async {
        let model = await started()
        await runsSettle()
        #expect(server.open("/logs/stream").isEmpty)
        model.setLogVisible(true)
        await runsEventually("open") { server.open("/logs/stream").count == 1 }
        model.setLogVisible(false)
        await runsEventually("closed") { server.open("/logs/stream").isEmpty }
    }

    @Test func theLogGoesOnWhenThePausedRunResumesOnTheWeb() async {
        let model = await started()
        model.setLogVisible(true)
        await runsEventually("open") { server.open("/logs/stream").count == 1 }
        (run.status, run.pausable, run.resumable) = ("paused", false, true)
        server.open("/logs/stream")[0].send("done", #"{"status":"paused"}"#)
        server.open("/run-1/stream")[0].send("message", run.tick)
        await runsEventually("paused") { model.state.controls == [.resume, .cancel] && model.state.logPhase == .ended }
        #expect(server.open("/run-1/stream").count == 1)
        run.status = "running"
        server.open("/run-1/stream")[0].send("message", run.tick)
        await runsEventually("log again") { server.open("/logs/stream").count == 1 && status(model) == .running }
    }

    // MARK: State

    @Test func aTickWithProgressLoadsOnlyTheNewRows() async {
        run.scores = [1, 2]
        run.log = [1, 2, 3]
        let model = await started()
        run.scores += [3]
        run.log += [4]
        server.open("/run-1/stream")[0].send("message", run.tick)
        await runsEventually("new score") { model.state.run?.points.count == 3 }
        #expect(server.requests.last == "GET /optimizations/run-1?since_progress=2&since_log=3")
        #expect(model.state.run?.scores?.now == 3)
        #expect(model.state.logLines.map(\.id) == [1, 2, 3, 4])
        server.open("/run-1/stream")[0].send("message", run.tick)
        await runsSettle()
        #expect(server.requests.count == 2)
    }

    @Test func aRunThatRestartedOnTheWebLoadsWhole() async {
        run.scores = [1, 2]
        run.log = [1, 2, 3]
        let model = await started()
        server.open("/run-1/stream")[0].send("message", run.tick)
        run.scores = [5]
        run.log = [9]
        server.open("/run-1/stream")[0].send("message", run.tick)
        await runsEventually("new run") { model.state.run?.points.map(\.score) == [5] }
        #expect(model.state.logLines.map(\.id) == [9])
    }

    @Test func theLastLoadComesWhenTheRunEnds() async {
        let model = await started()
        run.status = "success"
        let stream = server.open("/run-1/stream")[0]
        stream.send("message", run.tick)
        stream.send("done", #"{"status":"success"}"#)
        await runsEventually("ended") { status(model) == .success && model.state.controls.isEmpty && server.requests.count == 2 }
        await runsSettle()
        #expect(server.requests.count == 2)
        #expect(server.open("stream").isEmpty)
        #expect(server.streams.count == 1)
    }

    @Test func aLateAnswerDoesNotReplaceANewerState() async {
        run.scores = [1]
        let model = await started()
        let gate = RunsGate()
        let old = run.detail(RunsRequest(.get, ["optimizations", "run-1"]))
        var isFirst = true
        server.answer = { [run] request in
            guard isFirst else { return run.answer(request) }
            isFirst = false
            await gate.pass()
            return old
        }
        run.scores += [2]
        server.open("/run-1/stream")[0].send("message", run.tick)
        await runsEventually("slow load") { gate.isReached }
        (run.status, run.pausable, run.resumable) = ("paused", false, true)
        server.open("/run-1/stream")[0].send("message", run.tick)
        await runsEventually("paused") { status(model) == .paused }
        var shown: Set<RunStatus> = []
        model.onChange = { shown.insert($0.run!.status) }
        gate.open()
        await runsEventually("asked again") { model.state.controls == [.resume, .cancel] }
        #expect(shown == [.paused])
        #expect(model.state.run?.points.count == 2)
    }

    @Test func anAnswerFromBeforeTheBackgroundIsDropped() async {
        let model = model()
        let gate = RunsGate()
        server.answer = { _ in
            await gate.pass()
            return .ok(#"{"optimization_id":"run-1","status":"running"}"#)
        }
        model.start()
        await runsEventually("slow load") { gate.isReached }
        model.stop()
        run.status = "success"
        server.answer = { [run] in run.answer($0) }
        model.start()
        await runsEventually("new state") { status(model) == .success }
        gate.open()
        await runsSettle()
        #expect(status(model) == .success)
    }

    @Test func thePageLearnsLaterThatARunCanPause() async {
        run.pausable = false
        let model = await started()
        run.pausable = true
        server.open("/run-1/stream")[0].send("message", run.tick)
        await runsSettle()
        #expect(model.state.controls == [.cancel])
        clock.time.advance(11)
        server.open("/run-1/stream")[0].send("message", run.tick)
        await runsEventually("pause") { model.state.controls == [.cancel, .pause] }
    }

    @Test func anotherPersonsRunIsNotFound() async {
        for (role, username) in [("viewer", "noa"), (nil, "noa")] {
            run.role = role
            run.username = username
            let model = model()
            model.start()
            await runsEventually("not found") { model.state.phase == .notFound }
            #expect(model.state.run == nil)
        }
        #expect(server.streams.isEmpty)
    }

    @Test func aDeletedRunIsNotFound() async {
        let model = await started()
        server.answer = { _ in .error(404, "optimization.not_found") }
        server.open("/run-1/stream")[0].send("error", #"{"error":"Optimization not found"}"#)
        await runsEventually("not found") { model.state.phase == .notFound }
        await runsSettle()
        #expect(server.open("stream").isEmpty)
    }

    // MARK: Offline

    @Test func offlineKeepsTheContentAndTurnsControlsOff() async {
        run.log = [1]
        run.scores = [1]
        let model = await started()
        #expect(model.state.controls == [.cancel, .pause])
        run.isOnline = false
        server.streamsWork = false
        model.networkChanged(isOnline: false)
        #expect(model.state.isOffline)
        #expect(model.state.controls.isEmpty)
        #expect(model.state.run?.points.count == 1)
        #expect(model.state.logLines.count == 1)
        await model.refresh()
        #expect(model.state.phase == .ready)
        #expect(model.state.logLines.count == 1)
        run.isOnline = true
        server.streamsWork = true
        run.status = "paused"
        model.networkChanged(isOnline: true)
        await runsEventually("back") { status(model) == .paused && !model.state.isOffline && !model.state.isStale }
    }

    @Test func aFailedLoadOnReturnRepairsItself() async {
        let model = await started()
        model.stop()
        run.isOnline = false
        model.start()
        await runsEventually("stale") { model.state.isOffline && server.open("/run-1/stream").count == 1 }
        #expect(model.state.controls.isEmpty)
        run.isOnline = true
        clock.time.advance(1)
        server.open("/run-1/stream")[0].send("message", run.tick)
        await runsEventually("fresh") { model.state.controls == [.cancel, .pause] }
    }

    @Test func aStreamThatFailsWaitsLongerEachTime() async {
        server.streamsWork = false
        let model = model()
        model.start()
        for count in 1...6 {
            await runsEventually("sleep \(count)") { clock.sleeps.count == count }
            clock.wake()
        }
        #expect(clock.sleeps.prefix(6) == [1, 2, 4, 8, 15, 15])
        #expect(model.state.run != nil)
        model.stop()
    }

    // MARK: Repeated failures

    private let brokenServer = RunsResponse.error(500, "x")

    /// Wakes each sleeper in turn. A loop that does not sleep shows as a request count that grows on its own.
    private func delays(_ count: Int) async -> [Double] {
        for number in 1...count {
            await runsEventually("sleep \(number)") { clock.sleeps.count >= number }
            clock.time.advance(clock.sleeps.last ?? 0)
            clock.wake()
        }
        return Array(clock.sleeps.prefix(count))
    }

    @Test(arguments: [429, 500])
    func aFinalRunWhoseLoadFailsWaitsLongerEachTime(code: Int) async {
        run.status = "success"
        let model = model()
        await model.refresh()
        server.answer = { _ in .error(code, "x") }
        server.onStream = { [run] in
            $0.send("message", run.tick)
            $0.send("done", #"{"status":"success"}"#)
        }
        model.start()
        await runsSettle()
        #expect(server.requests.count <= 3)
        #expect(server.streams.count <= 2)
        #expect(await delays(5) == [1, 2, 4, 8, 15])
        await runsSettle()
        #expect(server.requests.count <= 8)
        #expect(server.streams.count <= 7)

        server.answer = { [run] in run.answer($0) }
        await model.refresh()
        #expect(!model.state.isStale)
        model.stop()
    }

    @Test func ticksDoNotRepeatAFailedLoad() async {
        let model = await started()
        server.answer = { [brokenServer] _ in brokenServer }
        let stream = server.open("/run-1/stream")[0]
        for _ in 0..<20 {
            run.scores.append(1)
            stream.send("message", run.tick)
            try? await Task.sleep(for: .milliseconds(3))
        }
        await runsEventually("the load failed") { model.state.failure != nil }
        await runsSettle()
        #expect(server.requests.count == 2)
        server.answer = { [run] in run.answer($0) }
        #expect(await delays(1) == [1])
        await runsEventually("repaired") { !model.state.isStale && model.state.run?.points.count == 20 }
    }

    @Test func aNewFinalStateOfTheServerDoesNotLoop() async {
        run.status = "archived"
        let model = model()
        server.onStream = { [run] in
            $0.send("message", run.tick)
            $0.send("done", #"{"status":"archived"}"#)
        }
        model.start()
        await runsSettle()
        #expect(server.requests.count <= 3)
        #expect(server.streams.count <= 2)
        #expect(await delays(3) == [1, 2, 4])
        model.stop()
    }

    @Test func aLogThatEndsAtOnceDoesNotOpenAtEachTick() async {
        let model = await started()
        server.onStream = { if $0.target.contains("/logs/") { $0.send("done", #"{"status":"running"}"#) } }
        model.setLogVisible(true)
        for _ in 0..<20 {
            server.open("/run-1/stream").first?.send("message", run.tick)
            try? await Task.sleep(for: .milliseconds(3))
        }
        #expect(server.streams.filter { $0.target.contains("/logs/") }.count == 1)
        clock.time.advance(11)
        server.open("/run-1/stream").first?.send("message", run.tick)
        await runsEventually("opens again") { server.streams.filter { $0.target.contains("/logs/") }.count == 2 }
    }

    @Test(arguments: [false, true])
    func aStreamThatDropsAfterOneEventWaitsLongerEachTime(isLog: Bool) async {
        run.log = [1]
        let model = await started()
        if isLog {
            server.onStream = { [run] in
                run.openLog($0)
                $0.drop()
            }
            model.setLogVisible(true)
        } else {
            server.onStream = { [run] in
                $0.send("message", run.tick)
                $0.drop()
            }
            server.open("/run-1/stream")[0].drop()
        }
        #expect(await delays(4) == [1, 2, 4, 8])
        model.stop()
    }

    // MARK: Controls

    @Test(arguments: [RunControl.pause, .cancel])
    func aControlAsksThenShowsTheServersState(control: RunControl) async {
        let model = await started()
        model.ask(control)
        #expect(model.state.prompt == control)
        model.dismissPrompt()
        #expect(model.state.prompt == nil)
        #expect(!server.requests.contains { $0.hasPrefix("POST") })
        model.ask(control)
        await model.confirm(control)
        #expect(server.requests.filter { $0.hasPrefix("POST") } == ["POST /optimizations/run-1/\(control.rawValue)"])
        #expect(status(model) == (control == .pause ? .paused : .cancelled))
        #expect(model.state.notice == nil)
    }

    @Test func theStateDoesNotChangeBeforeTheServerAnswers() async {
        let model = await started()
        let gate = RunsGate()
        server.answer = { [run] request in
            if request.method == .post { await gate.pass() }
            return run.answer(request)
        }
        model.ask(.pause)
        let confirm = Task { await model.confirm(.pause) }
        await runsEventually("sent") { gate.isReached }
        #expect(status(model) == .running)
        #expect(model.state.busy == .pause)
        #expect(model.state.controls.isEmpty)
        gate.open()
        await confirm.value
        #expect(status(model) == .paused)
        #expect(model.state.controls == [.resume, .cancel])
    }

    @Test func resumeWorksAndTheStreamStaysOpen() async {
        (run.status, run.pausable, run.resumable) = ("paused", false, true)
        let model = await started()
        model.ask(.resume)
        await model.confirm(.resume)
        #expect(status(model) == .pending)
        #expect(model.state.controls == [.cancel])
        await runsEventually("one stream") { server.open("/run-1/stream").count == 1 }
    }

    @Test func aRefusedControlShowsWhyAndTheRealState() async {
        let model = await started()
        run.refusal = .error(409, "optimization.pause_wrong_status")
        run.status = "success"
        model.ask(.pause)
        await model.confirm(.pause)
        #expect(model.state.notice == RunControlNotice(runID: "run-1", control: .pause, problem: .stateChanged))
        #expect(status(model) == .success)
        #expect(model.state.controls.isEmpty)
    }

    @Test func aControlWithNoAnswerIsNotSentAgain() async {
        let model = await started()
        server.answer = { [run] request in
            let answer = run.answer(request)
            return request.method == .post ? nil : answer
        }
        model.ask(.pause)
        await model.confirm(.pause)
        #expect(model.state.notice?.problem == .unconfirmed)
        #expect(status(model) == .paused)
        #expect(server.requests.filter { $0.hasPrefix("POST") }.count == 1)
    }

    @Test func aControlThatIsNoLongerAllowedIsNotSent() async {
        let model = await started()
        model.ask(.pause)
        run.status = "validating"
        server.open("/run-1/stream")[0].send("message", run.tick)
        await runsEventually("new state") { status(model) == .validating }
        await model.confirm(.pause)
        #expect(!server.requests.contains { $0.hasPrefix("POST") })
        #expect(model.state.notice?.problem == .stateChanged)
    }

    // MARK: Consent

    private static let consentMissing = RunsResponse.error(403, "ai_consent.required")

    private var posts: [String] { server.requests.filter { $0.hasPrefix("POST") } }

    private func paused() async -> RunDetailModel {
        (run.status, run.pausable, run.resumable) = ("paused", false, true)
        return await started()
    }

    @Test func aResumeAsksForTheConsentFirst() async {
        let model = await paused()
        var asked: [Bool] = []
        model.requireConsent = { wasRefused in
            asked.append(wasRefused)
            #expect(posts.isEmpty)
            #expect(model.state.busy == .resume)
            return true
        }
        await model.confirm(.resume)
        #expect(asked == [false])
        #expect(posts == ["POST /optimizations/run-1/resume"])
        #expect(status(model) == .pending)
    }

    @Test func notNowLeavesTheRunAsItIs() async {
        let model = await paused()
        model.requireConsent = { _ in false }
        let requests = server.requests
        await model.confirm(.resume)
        #expect(server.requests == requests)
        #expect(status(model) == .paused)
        #expect(model.state.notice == nil)
        #expect(model.state.controls == [.resume, .cancel])
    }

    @Test(arguments: [true, false]) func aResumeWithoutConsentAsksAgain(isAllowed: Bool) async {
        let model = await paused()
        run.refusal = Self.consentMissing
        var asked: [Bool] = []
        model.requireConsent = { [run] wasRefused in
            asked.append(wasRefused)
            guard wasRefused else { return true }
            run.refusal = nil
            return isAllowed
        }
        await model.confirm(.resume)
        #expect(asked == [false, true])
        #expect(posts.count == (isAllowed ? 2 : 1))
        #expect(status(model) == (isAllowed ? .pending : .paused))
        #expect(model.state.notice == nil)
        #expect(model.state.busy == nil)
    }

    @Test func aResumeRepeatsOnlyOneTime() async {
        let model = await paused()
        run.refusal = Self.consentMissing
        model.requireConsent = { _ in true }
        await model.confirm(.resume)
        #expect(posts.count == 2)
        #expect(model.state.notice?.problem == .notAllowed)
    }

    @Test func aRunThatChangedDuringTheQuestionDoesNotResume() async {
        let model = await paused()
        model.requireConsent = { [run, server] _ in
            (run.status, run.resumable) = ("running", false)
            server.open("/run-1/stream")[0].send("message", run.tick)
            await runsEventually("new state") { model.state.run?.status == .running }
            return true
        }
        await model.confirm(.resume)
        #expect(posts.isEmpty)
        #expect(model.state.notice?.problem == .stateChanged)
        #expect(model.state.busy == nil)
    }

    /// The question has links to the web, so the person can come back while the run loads again.
    @Test func aTripToAnotherAppDuringTheQuestionDoesNotStopTheResume() async {
        let model = await paused()
        model.requireConsent = { _ in
            model.stop()
            model.start()
            return true
        }
        await model.confirm(.resume)
        #expect(posts.count == 1)
        #expect(model.state.notice == nil)
    }

    @Test(arguments: [RunControl.pause, .cancel]) func otherControlsNeedNoConsent(control: RunControl) async {
        let model = await started()
        run.refusal = Self.consentMissing
        model.requireConsent = { _ in
            Issue.record("It asked")
            return true
        }
        await model.refresh()
        await model.confirm(control)
        #expect(posts.count == 1)
    }

    // MARK: Parts

    @Test func theBestVersionsFiles() async throws {
        server.answer = { request in
            if request.target.hasSuffix("/repository/tree") { return .ok(RunFixtures.tree) }
            if request.target.contains("/repository/file") { return .ok(RunFixtures.file) }
            return .ok(RunFixtures.detail)
        }
        let model = RunDetailModel(runID: "run-1", connection: server, me: "dana", pace: clock.pace)
        await model.refresh()
        await model.loadFiles()
        let files = try #require(model.state.files.value)
        #expect(files.files.map(\.path) == ["app/main.py", "notes.md"])
        #expect(files.isComplete)
        await open(files.files[0], in: model)
        #expect(model.state.opened?.content.value == .text("import os\nRATE = 2\n"))
        #expect(server.requests.last == "GET /optimizations/run-1/repository/file?path=app%2Fmain.py")
        let count = server.requests.count
        await open(files.files[1], in: model)
        #expect(model.state.opened?.content.value == .text("faster\n"))
        #expect(server.requests.count == count)
        // The list is there, so the next look at it needs no request.
        await model.loadFiles()
        #expect(server.requests.count == count)
        await model.loadFiles(again: true)
        #expect(server.requests.count == count + 1)
    }

    @Test func aRunThatStayedAtItsStartShowsTheRepository() async {
        server.answer = {
            $0.target.contains("/repository/")
                ? .ok(RunFixtures.tree)
                : .ok(#"{"optimization_id":"run-1","status":"success","username":"dana","blackbox_result":{"best_candidate":""}}"#)
        }
        let model = RunDetailModel(runID: "run-1", connection: server, me: "dana", pace: clock.pace)
        await model.refresh()
        await model.loadFiles()
        #expect(model.state.files.value?.changed.isEmpty == true)
        #expect(model.state.files.value?.unchanged.map(\.path) == ["app/main.py"])
    }

    @Test func aLateAnswerDoesNotReplaceTheFileOpenedNow() async {
        let (first, second) = (RunFiles.File(path: "a.txt", change: nil), RunFiles.File(path: "b.txt", change: nil))
        let gate = RunsGate()
        server.answer = { request in
            if request.target.hasSuffix("a.txt") { await gate.pass() }
            return .ok(#"{"content":"\#(request.target.suffix(5))"}"#)
        }
        let model = RunDetailModel(runID: "run-1", connection: server, me: "dana", pace: clock.pace)
        model.open(first)
        #expect(model.state.opened == .init(file: first, content: RunPart(isLoading: true)))
        await runsEventually("request") { gate.isReached }
        await open(second, in: model)
        gate.open()
        await runsSettle()
        #expect(model.state.opened?.file == second)
        #expect(model.state.opened?.content.value == .text("b.txt"))
    }

    @Test func aFileThatDidNotLoadCanLoadAgain() async {
        let file = RunFiles.File(path: "a.txt", change: nil)
        let model = RunDetailModel(runID: "run-1", connection: server, me: "dana", pace: clock.pace)
        await open(file, in: model)
        #expect(model.state.opened?.content == RunPart(failure: .unreachable))
        await runsSettle()
        #expect(server.requests.count == 1)
        server.answer = { _ in .ok(#"{"too_large":true}"#) }
        await open(file, in: model)
        #expect(model.state.opened?.content == RunPart(value: .tooLarge))
    }

    private func open(_ file: RunFiles.File, in model: RunDetailModel) async {
        model.open(file)
        await runsEventually("the file loads") { model.state.opened?.content.isLoading == false }
    }

    @Test func aRefusedFileListStillShowsTheChangedFiles() async {
        server.answer = {
            $0.target.contains("/repository/") ? .error(403, "auth.phone_route_not_allowed") : .ok(RunFixtures.detail)
        }
        let model = RunDetailModel(runID: "run-1", connection: server, me: "dana", pace: clock.pace)
        await model.refresh()
        await model.loadFiles()
        #expect(model.state.files.value?.files.count == 2)
        #expect(model.state.files.value?.isComplete == false)
        #expect(model.state.files.failure == .refused(status: 403, code: "auth.phone_route_not_allowed"))
        #expect(model.state.files.failure?.canRetry == false)
        await runsSettle()
        #expect(server.requests.filter { $0.contains("/repository/") }.count == 1)
    }

    @Test func candidatePagesHaveNoRepeat() async {
        server.answer = { request in
            func page(_ ids: [Int], _ next: Int, _ more: Bool) -> RunsResponse {
                let rows = ids.map { #"{"candidate_id":"\#($0)","state":"running","call_count":\#(next)}"# }
                return .ok(#"{"candidates":[\#(rows.joined(separator: ","))],"next_offset":\#(next),"has_more":\#(more)}"#)
            }
            return request.target.contains("offset=0") ? page([1, 2], 2, true) : page([2, 3], 4, false)
        }
        let model = RunDetailModel(runID: "run-1", connection: server, me: "dana", pace: clock.pace)
        await model.loadCandidates()
        #expect(model.state.candidates.value?.map(\.id) == ["1", "2", "3"])
        #expect(model.state.candidates.value?[1].callCount == 4)
    }

    @Test func usageKeepsTheLastValueWhenAReloadFails() async {
        server.answer = { _ in .ok(RunFixtures.usage) }
        let model = RunDetailModel(runID: "run-1", connection: server, me: "dana", pace: clock.pace)
        await model.loadUsage()
        server.answer = { _ in nil }
        await model.loadUsage()
        #expect(model.state.usage.value?.total.inputTokens == 107)
        #expect(model.state.usage.failure == .unreachable)
    }

    @Test func aCancelledLoadOfAPartIsNoFailure() async {
        let gate = RunsGate()
        server.answer = { _ in
            await gate.pass()
            return nil
        }
        let model = RunDetailModel(runID: "run-1", connection: server, me: "dana", pace: clock.pace)
        let load = Task { await model.loadUsage() }
        await runsEventually("request") { gate.isReached }
        load.cancel()
        gate.open()
        await load.value
        #expect(model.state.usage.failure == nil)
        #expect(!model.state.usage.isLoading)
    }
}
