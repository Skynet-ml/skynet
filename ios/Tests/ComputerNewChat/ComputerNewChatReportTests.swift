import Foundation
import SkynetCore
import Testing

@testable import Skynet

struct ComputerNewChatReportTests {
    private typealias Report = ComputerNewChatReport

    @Test func groupsModelsByWhoPays() {
        let groups = Report.full.groups
        #expect(groups.map(\.id) == [.cli("codex"), .cli("claude"), .credit, .keys])
        #expect(groups.map { $0.models.map(\.id) } == [["codex/big"], ["claude/one"], ["credit/one"], ["key/one"]])
        #expect(groups.map(\.name) == ["Codex", "Claude Code", nil, nil])
        #expect(groups.allSatisfy { $0.block == nil && !$0.isUnsure })
        #expect(Report.full.key(of: Report.full.models[3])?.lastCharacters == "1234")
    }

    @Test func leavesOutWhatIsNotThere() {
        var report = Report.full
        report.clis[0].isInstalled = false
        report.models.removeAll { $0.payer == .credit || $0.payer == .key("k1") }
        #expect(report.groups.map(\.id) == [.cli("claude")])
        #expect(report.block(of: report.models[0]) == .off)
    }

    @Test func aSignedOutCLIIsGrayAlsoWithNoModels() {
        var report = Report.full
        report.clis[1].isSignedIn = .no
        report.models.remove(at: 1)
        #expect(report.groups[1].block == .signedOut)
        #expect(report.groups[1].models.isEmpty)
    }

    @Test func blocksAModelThatCannotRun() {
        var report = Report.full
        report.clis[0].isEnabled = false
        report.clis[1].isSignedIn = .no
        report.keys[0].works = .no
        #expect(report.models.map(report.block) == [.off, .signedOut, nil, .keyNotWorking])
        report.keys = []
        #expect(report.block(of: report.models[3]) == .keyNotWorking)
    }

    @Test func anUnknownStateStaysOpenAndIsNamed() {
        var report = Report.full
        report.clis[0].isSignedIn = .unknown
        report.keys[0].works = .unknown
        #expect(report.groups[0].isUnsure)
        #expect(report.models.allSatisfy { report.block(of: $0) == nil })
    }

    @Test func aCLIWithOnlyPausedAccountsSaysWhy() {
        var report = Report.full
        let end = Date(timeIntervalSince1970: 9)
        report.accounts[0].pause = .limitReached(until: end)
        #expect(report.block(of: report.models[0]) == nil)
        report.accounts[1].pause = .byPerson
        #expect(report.block(of: report.models[0]) == .paused(.limitReached(until: end)))
    }

    @Test func aModelWithOnlyWiderModesIsBlocked() {
        var report = Report.full
        report.models[1].modes = [.fullAccess]
        #expect(report.block(of: report.models[1]) == .modeAboveLimit)
        report.highestMode = .fullAccess
        #expect(report.block(of: report.models[1]) == nil)
    }

    @Test func startsWithTheDefaults() {
        let (settings, gone) = Report.full.settle(nil)
        #expect(settings == ComputerNewChatSettings(model: "codex/big", accountID: "a1", mode: .supervised))
        #expect(gone.isEmpty)
    }

    @Test func keepsWantedChoices() {
        let wanted = ComputerNewChatSettings(
            model: "codex/big", accountID: "a2", effort: "high", isFast: true, isPlanning: true, mode: .auto)
        let (settings, gone) = Report.full.settle(wanted)
        #expect(settings == wanted)
        #expect(gone.isEmpty)
    }

    @Test func namesEachChoiceThatIsGone() {
        var report = Report.full
        report.highestMode = .supervised
        report.models[0].hasFastAnswers = false
        report.models[0].hasPlanMode = false
        let (settings, gone) = report.settle(
            ComputerNewChatSettings(
                model: "codex/big", accountID: "a9", effort: "max", isFast: true, isPlanning: true, mode: .auto))
        #expect(settings == ComputerNewChatSettings(model: "codex/big", accountID: "a1", mode: .supervised))
        #expect(gone == [.account, .effort, .fast, .plan, .mode])
    }

    @Test func aModelThatIsGoneTakesOnlyItsOwnChoicesAway() {
        let (settings, gone) = Report.full.settle(
            ComputerNewChatSettings(model: "x", accountID: "a9", effort: "max", isFast: true, mode: .auto))
        #expect(settings == ComputerNewChatSettings(model: "codex/big", accountID: "a1", mode: .auto))
        #expect(gone == [.model])
    }

    @Test func choosesNoOtherPayerByItself() {
        var report = Report.full
        report.accounts[0].pause = .byPerson
        #expect(report.settle(nil).settings.accountID == nil)
        report.clis[0].isSignedIn = .no
        #expect(report.settle(nil).settings.model == nil)
        report.defaultModel = nil
        #expect(report.settle(nil).settings.model == nil)
    }

    @Test func theDefaultModeIsNeverWider() {
        var report = Report.full
        report.defaultMode = .fullAccess
        #expect(report.settle(nil).settings.mode == .auto)
        report.defaultMode = .supervised
        report.models[0].modes = [.auto]
        #expect(report.settle(nil).settings.mode == nil)
    }

    @Test func settlesThePlace() {
        let report = Report.full
        #expect(report.settle(.folder("f1")) == (.folder("f1"), nil))
        #expect(report.settle(.folder("f9")) == (nil, .folder))
        #expect(report.settle(.repository("r9", branch: "main")) == (nil, .folder))
        #expect(report.settle(.repository("r1", branch: "next")) == (.repository("r1", branch: "next"), nil))
        #expect(report.settle(.repository("r1", branch: "x")) == (.repository("r1", branch: "main"), .branch))
        #expect(report.settle(.repository("r2", branch: nil)) == (.repository("r2", branch: nil), nil))
    }

    @MainActor
    @Test func storesOnlyIDs() throws {
        let name = "ComputerNewChatReportTests"
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let memory = ComputerNewChatDefaults(defaults: defaults)
        let settings = ComputerNewChatSettings(
            model: "codex/big", accountID: "a2", effort: "high", isFast: true, isPlanning: true, mode: .auto)
        let place = ComputerNewChatTarget.repository("r1", branch: "secret-branch")
        memory.save(settings, computerID: "c1", key: place.memoryKey)
        memory.save(settings, computerID: "c2", key: "folder:f1")

        let again = ComputerNewChatDefaults(defaults: defaults)
        #expect(again.settings(computerID: "c1", key: "repository:r1") == settings)
        #expect(again.settings(computerID: "c1", key: "folder:f1") == nil)
        let data = try #require(defaults.data(forKey: ComputerNewChatDefaults.storageKey))
        #expect(!String(decoding: data, as: UTF8.self).contains("secret-branch"))

        again.delete(computerID: "c1")
        #expect(memory.settings(computerID: "c1", key: "repository:r1") == nil)
        #expect(memory.settings(computerID: "c2", key: "folder:f1") == settings)
        memory.deleteAll()
        #expect(memory.settings(computerID: "c2", key: "folder:f1") == nil)
        defaults.set(Data([1]), forKey: ComputerNewChatDefaults.storageKey)
        #expect(memory.settings(computerID: "c2", key: "folder:f1") == nil)
    }
}
