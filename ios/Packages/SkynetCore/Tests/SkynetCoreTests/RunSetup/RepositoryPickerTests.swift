import Foundation
import Testing

@testable import SkynetCore

@MainActor
struct RepositoryPickerTests {
    let server = FakeSetupServer()
    let clock = SetupClock()

    private func model(recent: [RunSetupPick] = []) -> RepositoryPickerModel {
        RepositoryPickerModel(connection: server, recent: recent, pace: clock.pace)
    }

    private func names(_ model: RepositoryPickerModel) -> [String] { model.state.repositories.map(\.fullName) }

    @Test func recentOnesComeFirstWithNoRepeat() async {
        server.repositories = ["octo/a", "octo/b", "octo/c"]
        let model = model(recent: [
            .init(repository: "Octo/C", branch: "dev"), .init(repository: "public/tool", branch: "main"),
        ])
        await model.load()
        #expect(names(model) == ["octo/c", "public/tool", "octo/a", "octo/b"])
    }

    @Test func pagesShowEachRepositoryOnce() async {
        server.repositories = (0..<100).map { "octo/r\($0)" }
        let model = model(recent: [.init(repository: "octo/r99", branch: "main")])
        await model.load()
        #expect(model.state.isCapped)
        #expect(model.state.repositories.count == 25)
        while model.state.hasMoreRepositories { model.showMoreRepositories() }
        #expect(names(model).count == 100)
        #expect(Set(names(model)).count == 100)
    }

    @Test func aSearchWaitsForTheTypingAndFiltersTheRecentOnes() async {
        server.repositories = ["octo/parser"]
        let model = model(recent: [.init(repository: "octo/site", branch: "main")])
        let first = Task { await model.setSearch("p") }
        await setupEventually("the first letter waits") { clock.isWaiting }
        let second = Task { await model.setSearch("parser") }
        await setupEventually("the word waits") { clock.sleeps.count == 2 }
        clock.wake()
        await first.value
        await second.value
        #expect(server.requests.map(\.target) == ["/connectors/github/repos?search=parser"])
        #expect(names(model) == ["octo/parser"])
    }

    @Test func aLateSearchDoesNotReplaceTheNewList() async {
        let model = model()
        let gate = SetupGate()
        server.intercept = { request in
            guard query(request, "search") == nil else { return nil }
            await gate.pass()
            return .ok(["repositories": [["full_name": "octo/old"]]])
        }
        server.repositories = ["octo/new"]
        let old = Task { await model.load() }
        await setupEventually("the old load is on its way") { gate.isReached }
        let new = Task { await model.setSearch("new") }
        await setupEventually("the search waits") { clock.isWaiting }
        clock.wake()
        await new.value
        gate.open()
        await old.value
        #expect(names(model) == ["octo/new"])
        #expect(!model.state.isLoading)
    }

    @Test func theRecentBranchThenTheDefaultBranchIsChosen() async {
        server.branches = ["a", "dev", "main"]
        let model = model(recent: [.init(repository: "octo/parser", branch: "dev")])
        await model.load()
        await model.choose(model.state.repositories[0])
        #expect(model.state.pick == .init(repository: "octo/parser", branch: "dev"))
        #expect(model.state.branches == ["main", "a", "dev"])
        await model.choose(model.state.repositories[1])
        #expect(model.state.pick == .init(repository: "octo/site", branch: "main"))
    }

    @Test func branchesHaveSearchAndPages() async {
        server.branches = (0..<300).map { "feat/b\($0)" }
        let model = model()
        await model.load()
        await model.choose(model.state.repositories[0])
        #expect(model.state.branches.count == 25)
        #expect(model.state.areBranchesCapped)
        while model.state.hasMoreBranches { model.showMoreBranches() }
        #expect(Set(model.state.branches).count == 301)
        model.setBranchSearch("B299")
        #expect(model.state.branches == ["feat/b299"])
        // The list ends at 300, so a typed name can be a real branch.
        model.setBranchSearch(" release/9 ")
        #expect(model.state.typedBranch == "release/9")
        model.chooseBranch(" release/9 ")
        #expect(model.state.branch == "release/9")
    }

    @Test func aTypedBranchMustExistWhenTheListIsComplete() async {
        let model = model()
        await model.load()
        await model.choose(model.state.repositories[0])
        model.chooseBranch("nope")
        #expect(model.state.branch == "main")
        model.chooseBranch("dev")
        #expect(model.state.branch == "dev")
    }

    @Test func anEmptyRepositoryHasNoPick() async {
        server.branches = []
        server.defaultBranch = nil
        let model = model()
        await model.load()
        await model.choose(model.state.repositories[0])
        #expect(model.state.isRepositoryEmpty)
        #expect(model.state.pick == nil)
    }

    @Test func lateBranchesOfAnotherRepositoryAreDropped() async {
        let model = model()
        await model.load()
        let gate = SetupGate()
        server.intercept = { request in
            guard query(request, "repo") == "octo/parser" else { return nil }
            await gate.pass()
            return .ok(["default_branch": "old", "branches": ["old"]])
        }
        let first = Task { await model.choose(model.state.repositories[0]) }
        await setupEventually("the first repository loads") { gate.isReached }
        await model.choose(model.state.repositories[1])
        gate.open()
        await first.value
        #expect(model.state.pick == .init(repository: "octo/site", branch: "main"))
    }

    @Test func aLostConnectionToGitHubIsTold() async {
        var asked = 0
        let model = model()
        model.onNeedsGitHub = { asked += 1 }
        server.intercept = { _ in .error(409, "connectors.expired") }
        await model.load()
        #expect(model.state.problem == .gitHubNeeded)
        #expect(asked == 1)
        server.intercept = { _ in .error(429, "connectors.rate_limited") }
        await model.load()
        #expect(model.state.problem == .other(status: 429))
        #expect(asked == 1)
    }

    @Test func recentPicksKeepFive() {
        let model = model()
        for index in 0..<7 { model.remember(.init(repository: "octo/r\(index)", branch: "main")) }
        model.remember(.init(repository: "OCTO/R5", branch: "dev"))
        #expect(model.state.recent.map(\.repository) == ["OCTO/R5", "octo/r6", "octo/r4", "octo/r3", "octo/r2"])
    }
}
