import Foundation
import SkynetCore
import Testing

@testable import Skynet

/// The place and the choices.
@MainActor
struct ComputerNewChatModelTests {
    private let world = NewChatWorld()
    private var model: ComputerNewChatModel { world.model }

    // MARK: Place

    @Test func listsCloudAndPairedComputers() async {
        await model.computers.load()
        #expect(model.place == .cloud)
        #expect(model.rows.map(\.id) == ["c1", "c2", "c4"])
        #expect(model.rows[1].status == .offline(lastSeen: Date(timeIntervalSince1970: 1)))
        #expect(model.canSelect(.cloud) && model.canSelect(.computer("c1")))
        #expect(!model.canSelect(.computer("c2")) && !model.canSelect(.computer("c3")))
        await model.select(.computer("c2"))
        #expect(model.place == .cloud)
        #expect(world.world.key.questions == 0)
    }

    @Test func cloudNeverOffersACLI() async {
        await world.ready()
        let link = world.link
        await model.select(.cloud)
        #expect(model.report == nil && model.settings == nil && model.target == nil && model.accounts.isEmpty)
        #expect(!model.canSend)
        await model.send()
        #expect(link.starts.inputs.isEmpty)
        #expect(model.text == " Fix it ")
    }

    @Test func aLockedComputerShowsNothing() async {
        await model.computers.load()
        world.world.key.error = .cancelled
        await model.select(.computer("c1"))
        #expect(model.access == .locked && world.links.isEmpty)
        world.world.key.error = .noPasscode
        await model.openComputer()
        #expect(model.access == .noPasscode && model.obstacle == .locked)
        world.world.key.error = nil
        await model.openComputer()
        #expect(model.access == .open && world.links.count == 1)
    }

    @Test func aSecondTapDuringTheQuestionDoesNotAskAgain() async {
        await model.computers.load()
        let gate = Gate()
        world.world.key.gates["c1"] = gate
        let first = Task { await model.select(.computer("c1")) }
        await gate.isReached()
        await model.openComputer()
        #expect(world.world.key.questions == 1)
        gate.open()
        await first.value
        #expect(world.links.count == 1)
    }

    @Test func anotherPlaceDuringTheQuestionWins() async {
        await model.computers.load()
        let gate = Gate()
        world.world.key.gates["c1"] = gate
        let first = Task { await model.select(.computer("c1")) }
        await gate.isReached()
        await model.select(.computer("c4"))
        gate.open()
        await first.value
        #expect(model.place == .computer("c4") && model.access == .open)
        #expect(world.links.count == 1)
    }

    @Test func anAnswerOfTheComputerBeforeDoesNotCount() async {
        await model.computers.load()
        await model.select(.computer("c1"))
        let old = world.link
        old.emit(.connected)
        await eventually("the first read starts") { old.reports.inputs.count == 1 }
        var other = ComputerNewChatReport.full
        other.folders = [.init(id: "f7", name: "Other")]
        await world.open(other, on: "c4")
        await old.reports.finish(0, .success(.full))
        old.emit(.stopped(.removed))
        await settleTasks()
        #expect(model.report == other && model.connection == .connected)
        #expect(world.world.store.saved.contains { $0.id == "c1" })
    }

    // MARK: Report

    @Test func onlyTheNewestReadCounts() async {
        await world.open()
        let link = world.link
        async let first: Void = model.load()
        await eventually("the first read starts") { link.reports.inputs.count == 2 }
        async let second: Void = model.load()
        await eventually("the second read starts") { link.reports.inputs.count == 3 }
        var newest = ComputerNewChatReport.full
        newest.highestMode = .supervised
        await link.reports.finish(2, .success(newest))
        await second
        await link.reports.finish(1, .success(.full))
        await first
        #expect(model.report == newest)
    }

    @Test func aFailedReadKeepsTheChoicesAndClosesTheStart() async {
        await world.ready()
        let settings = model.settings
        let load = Task { await model.load() }
        await world.link.reports.finish(1, .failure(RelayFailure.answerLost))
        await load.value
        #expect(model.failure == .answerLost && model.obstacle == .notLoaded && !model.canSend)
        #expect(model.settings == settings)
        let retry = Task { await model.retry() }
        await world.link.reports.finish(2, .success(.full))
        await retry.value
        #expect(model.failure == nil && model.canSend)
    }

    @Test func anOlderComputerNeedsAnUpdate() async {
        await model.computers.load()
        await model.select(.computer("c1"))
        world.link.emit(.connected)
        await world.link.reports.finish(0, .failure(RelayFailure.refused(code: "not_supported", reason: "old")))
        await eventually("the failure shows") { model.failure == .updateNeeded(.computer) }
    }

    @Test func noApprovedFolder() async {
        var report = ComputerNewChatReport.full
        report.folders = []
        report.repositories = []
        await world.open(report)
        model.text = "Hi"
        #expect(model.obstacle == .noFolders && !model.canSend)
        #expect(model.obstacle?.textKey == "mobile.computer_new_chat.no_folders")
    }

    // MARK: Folder

    @Test func theFolderComesFirst() async {
        await world.open()
        model.text = "Hi"
        #expect(model.settings == nil && model.obstacle == .missing(.folder))
        model.choose(folder: "f9")
        #expect(model.target == nil)
        model.choose(folder: "f1")
        #expect(model.settings?.model == "codex/big" && model.canSend)
    }

    @Test func aRepositoryNeedsABranch() async {
        await world.open()
        model.text = "Hi"
        model.choose(repository: "r1")
        #expect(model.target == .repository("r1", branch: "main"))
        model.choose(branch: "x")
        model.choose(branch: "next")
        #expect(model.target == .repository("r1", branch: "next"))
        model.choose(repository: "r2")
        #expect(model.obstacle == .missing(.branch))
        model.choose(branch: "one")
        #expect(model.canSend)
    }

    @Test func eachFolderHasItsLastChoice() async {
        world.memory.saved["c1/folder:f2"] = ComputerNewChatSettings(model: "credit/one", isPlanning: true, mode: .auto)
        await world.open()
        model.choose(folder: "f2")
        #expect(model.settings == ComputerNewChatSettings(model: "credit/one", isPlanning: true, mode: .auto))
        #expect(model.gone.isEmpty)
        model.choose(folder: "f1")
        #expect(model.settings == ComputerNewChatReport.full.settle(nil).settings)
    }

    @Test func aLastChoiceThatIsGoneBecomesTheDefault() async {
        world.memory.saved["c1/folder:f1"] = ComputerNewChatSettings(model: "old", mode: .fullAccess)
        await world.open()
        model.choose(folder: "f1")
        #expect(model.settings?.model == "codex/big" && model.settings?.mode == .supervised)
        #expect(model.gone == [.model, .mode])
        #expect(model.goneKey(.model) == "mobile.computer_new_chat.gone.default")
        model.choose(mode: .auto)
        #expect(model.gone == [.model])
        model.choose(folder: "f2")
        #expect(model.gone.isEmpty)
    }

    @Test func aLastChoiceWithNoDefaultAsksThePerson() async {
        world.memory.saved["c1/folder:f1"] = ComputerNewChatSettings(model: "old", mode: .supervised)
        var report = ComputerNewChatReport.full
        report.defaultModel = nil
        await world.ready(report)
        #expect(model.gone == [.model] && model.obstacle == .missing(.model))
        #expect(model.goneKey(.model) == "mobile.computer_new_chat.gone.choose")
    }

    @Test func aFolderThatGoesAwayDuringALoad() async {
        await world.ready()
        await world.update { $0.folders.removeFirst() }
        #expect(model.target == nil && model.settings == nil && model.gone == [.folder])
        #expect(model.goneKey(.folder) == "mobile.computer_new_chat.gone.choose")
        #expect(!model.canSend && model.text == " Fix it ")
        model.choose(folder: "f2")
        #expect(model.gone.isEmpty)
    }

    @Test func anotherFolderDuringALoadStays() async {
        await world.ready()
        let load = Task { await model.load() }
        await eventually("the read starts") { world.link.reports.inputs.count == 2 }
        model.choose(folder: "f2")
        model.choose(model: "credit/one")
        var report = ComputerNewChatReport.full
        report.folders.removeFirst()
        await world.link.reports.finish(1, .success(report))
        await load.value
        #expect(model.target == .folder("f2") && model.settings?.model == "credit/one" && model.gone.isEmpty)
    }

    // MARK: A list that is not complete

    /// Everything of the remembered choice that a list without all models can miss.
    private static let remembered = ComputerNewChatSettings(
        model: "codex/big", accountID: "a2", effort: "high", isFast: true, isPlanning: true, mode: .supervised)

    enum Missing: CaseIterable {
        case model, block, account, options

        func remove(from report: inout ComputerNewChatReport) {
            switch self {
            case .model: report.models.removeFirst()
            case .block: report.clis[0].isSignedIn = .no
            case .account: report.accounts.removeLast()
            case .options:
                report.models[0].efforts = []
                report.models[0].hasFastAnswers = false
            }
        }
    }

    /// Another payer is the default here, so a wrong fallback would change who pays.
    @Test(arguments: Missing.allCases)
    func aListThatIsNotCompleteKeepsTheLastChoice(_ missing: Missing) async throws {
        world.memory.saved["c1/folder:f1"] = Self.remembered
        var report = ComputerNewChatReport.full
        report.hasAllModels = false
        report.defaultModel = "credit/one"
        missing.remove(from: &report)
        await world.ready(report)
        #expect(model.settings == Self.remembered && model.gone.isEmpty)
        try #require(model.obstacle == .modelsIncomplete && !model.canSend)
        await model.send()
        #expect(world.link.starts.inputs.isEmpty)

        await world.update { $0 = .full }
        #expect(model.settings == Self.remembered && model.gone.isEmpty && model.canSend)
    }

    @Test func aCompleteListSaysThatTheModelIsGone() async {
        world.memory.saved["c1/folder:f1"] = Self.remembered
        var report = ComputerNewChatReport.full
        report.models.removeFirst()
        report.defaultModel = "credit/one"
        report.hasAllModels = false
        await world.ready(report)
        #expect(model.settings == Self.remembered)
        await world.update { $0.hasAllModels = true }
        #expect(model.settings?.model == "credit/one" && model.gone.contains(.model))
    }

    @Test func aChoiceInTheSheetStaysToo() async {
        await world.ready()
        model.choose(account: "a2")
        await world.update {
            $0.hasAllModels = false
            $0.models.removeFirst()
            $0.defaultModel = "claude/one"
        }
        #expect(model.settings?.model == "codex/big" && model.settings?.accountID == "a2" && !model.canSend)
    }

    @Test func thePersonCanChooseFromAListThatIsNotComplete() async {
        world.memory.saved["c1/folder:f1"] = Self.remembered
        var report = ComputerNewChatReport.full
        report.hasAllModels = false
        report.models.removeFirst()
        report.models.append(.init(id: "codex/small", name: "Small", payer: .cli("codex")))
        await world.ready(report)
        model.choose(model: "codex/small")
        // The account is here, so the same plan pays.
        #expect(model.settings?.accountID == "a2" && model.gone == [.effort, .fast, .plan] && model.canSend)
        model.choose(model: "credit/one")
        #expect(model.settings?.model == "credit/one" && model.settings?.accountID == nil && model.canSend)
    }

    /// The first model that can run is one with another payer, because the computer did not list the CLI yet.
    private static var withoutCLIModels: ComputerNewChatReport {
        var report = ComputerNewChatReport.full
        report.hasAllModels = false
        report.models.removeAll { $0.id == "codex/big" || $0.id == "claude/one" }
        report.defaultModel = "credit/one"
        return report
    }

    @Test func aListThatIsNotCompleteGivesNoDefault() async throws {
        await world.ready(Self.withoutCLIModels)
        #expect(model.settings == ComputerNewChatSettings() && model.gone.isEmpty)
        try #require(model.obstacle == .missing(.model) && !model.canSend)
        #expect(model.canCheckModels)
        await model.send()
        #expect(world.link.starts.inputs.isEmpty)

        await world.update { $0.folders.removeLast() }
        #expect(model.settings == ComputerNewChatSettings() && !model.canSend)
        await world.update { $0 = .full }
        #expect(model.settings == ComputerNewChatReport.full.settle(nil).settings && model.gone.isEmpty)
        #expect(model.settings?.model == "codex/big" && model.canSend && !model.canCheckModels)
    }

    @Test func aModelOfThePersonStaysWhenTheListIsComplete() async {
        await world.ready(Self.withoutCLIModels)
        model.choose(model: "credit/one")
        let chosen = ComputerNewChatSettings(model: "credit/one", mode: .supervised)
        #expect(model.settings == chosen && model.canSend && !model.canCheckModels)
        await world.update { $0 = .full }
        #expect(model.settings == chosen && model.gone.isEmpty && model.canSend)
    }

    // MARK: Model, account and modes

    @Test func aModelThatCannotRunCannotBeChosen() async {
        var report = ComputerNewChatReport.full
        report.clis[1].isSignedIn = .no
        await world.ready(report)
        model.choose(model: "claude/one")
        #expect(model.settings?.model == "codex/big")
        model.choose(model: "key/one")
        #expect(model.settings?.model == "key/one" && model.settings?.accountID == nil && model.canSend)
    }

    @Test func anotherModelResetsWhatItDoesNotHave() async {
        await world.ready()
        model.choose(effort: "high")
        model.set(fast: true)
        model.set(planning: true)
        model.choose(model: "credit/one")
        #expect(
            model.settings == ComputerNewChatSettings(model: "credit/one", isPlanning: true, mode: .supervised))
        #expect(model.gone == [.effort, .fast])
        model.choose(effort: "high")
        model.set(fast: true)
        #expect(model.settings?.effort == nil && model.settings?.isFast == false)
        model.choose(effort: "low")
        #expect(model.settings?.effort == "low" && model.gone == [.fast])
    }

    @Test func aPausedAccountCannotBeChosen() async {
        var report = ComputerNewChatReport.full
        report.accounts[1].pause = .byPerson
        await world.ready(report)
        #expect(model.accounts.map(\.id) == ["a1", "a2"])
        model.choose(account: "a2")
        #expect(model.settings?.accountID == "a1")
        await world.update {
            $0.accounts[0].pause = .limitReached(until: nil)
            $0.accounts[1].pause = nil
        }
        #expect(model.gone == [.account] && model.obstacle == .missing(.account))
        model.choose(account: "a2")
        #expect(model.canSend && model.gone.isEmpty)
    }

    @Test func aModeAboveTheLimitIsGray() async {
        await world.ready()
        #expect(model.modes == ComputerChatMode.allCases)
        #expect(model.modes.filter(model.isAboveLimit) == [.fullAccess])
        model.choose(mode: .fullAccess)
        #expect(model.settings?.mode == .supervised)
        model.choose(mode: .auto)
        await world.update { $0.highestMode = .supervised }
        #expect(model.settings?.mode == .supervised && model.gone == [.mode])
    }
}

/// Gives the tasks that a late answer started the time to end.
@MainActor
func settleTasks() async {
    for _ in 0..<50 { await Task.yield() }
    try? await Task.sleep(for: .milliseconds(20))
}
