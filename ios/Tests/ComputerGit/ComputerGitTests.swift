import Foundation
import Testing

@testable import Skynet

@MainActor
@Suite struct ComputerGitTests {
    private let computer = FakeGitComputer(.sample())
    private let confirming = FakeGitConfirming()
    private let git: ComputerGit

    init() {
        git = ComputerGit(
            computerName: "Studio", chatTitle: "Fix the login bug", isAllowed: true, commands: computer,
            confirming: confirming)
    }

    private func commit(_ message: String = "Fix login", andPush: Bool = false) async {
        git.message = message
        git.askToCommit(andPush: andPush)
        await git.confirm()
    }

    private func chosen(_ paths: String...) -> [ComputerGitChosenFile] {
        paths.map { ComputerGitChosenFile(path: $0, hash: "hash-of-\($0)") }
    }

    private var problems: [ComputerGitProblem?] {
        git.steps.map { if case .failed(let problem) = $0.state { problem } else { nil } }
    }

    // MARK: - The panel

    @Test func isHiddenAndAsksNothingWhenTheComputerDoesNotAllowIt() async {
        git.limitsChanged(isAllowed: false)
        await git.load()
        await git.loadBranches()
        #expect(!git.isAllowed && git.status == nil && git.writeProblem == .notAllowed)
        #expect(computer.statusReads == 0)
    }

    @Test func hidesWhenTheComputerStopsToAllowIt() async {
        computer.pullRequest = .sample()
        await git.load()
        await git.loadBranches()
        git.message = "Fix"
        git.askToCommit(andPush: false)
        #expect(git.question != nil && git.pullRequest != nil)
        computer.statusError = ComputerGitError.refused(.notAllowed)
        await git.load()
        #expect(!git.isAllowed && git.status == nil && git.branches == nil && git.question == nil)
        #expect(git.pullRequest == nil)
    }

    @Test func dropsAnAnswerThatComesAfterTheLimitsChanged() async {
        computer.holdsStatus = true
        let load = Task { await git.load() }
        await computer.waitUntilStatusIsHeld()
        git.limitsChanged(isAllowed: false)
        computer.releaseStatus()
        await load.value
        #expect(git.status == nil)
    }

    @Test func showsTheStatusAndThePullRequestWithItsChecks() async {
        computer.current.ahead = 2
        computer.current.behind = 1
        computer.pullRequest = .sample()
        await git.load()
        #expect(git.status == computer.current && git.pullRequest == computer.pullRequest)
        #expect(git.pullRequest?.checks.first?.state == .running)
        #expect(computer.pullRequestReads == ["fix/login"])
    }

    @Test(arguments: [
        (UnlockFailure.cancelled, ComputerGitProblem.notConfirmed), (.noPasscode, .noPasscode),
    ])
    func aClosedKeyLocksThePanel(reason: UnlockFailure, problem: ComputerGitProblem) async {
        await git.load()
        computer.statusError = ComputerGitError.locked(reason)
        await git.load()
        #expect(git.isLocked && git.statusProblem == problem && git.writeProblem == .oldStatus)
        computer.statusError = nil
        await git.load()
        #expect(!git.isLocked && git.writeProblem == nil)
    }

    @Test func showsTheDiffOfTheLastFile() async {
        computer.diffs = ["a.py": .init(text: "@@ a", isCut: false), "b.py": .init(text: "@@ b", isCut: true)]
        await git.load()
        // The person opens another file before the first answer.
        computer.onDiff = { [git, computer] path in
            guard path == "a.py" else { return }
            computer.onDiff = nil
            await git.showDiff(of: "b.py")
        }
        await git.showDiff(of: "a.py")
        #expect(git.openDiff == .init(path: "b.py", diff: .init(text: "@@ b", isCut: true)))
        git.closeDiff()
        #expect(git.openDiff == nil)
    }

    @Test func aDiffThatDoesNotLoadSaysWhy() async {
        await git.load()
        computer.diffError = ComputerGitError.locked(.cancelled)
        await git.showDiff(of: "a.py")
        #expect(git.openDiff?.problem == .notConfirmed && git.openDiff?.diff == nil && !git.isLocked)
        computer.diffError = nil
        await git.showDiff(of: "a.py")
        #expect(git.openDiff?.problem == nil && git.openDiff?.diff != nil)
        computer.diffError = ComputerGitError.refused(.notAllowed)
        await git.showDiff(of: "a.py")
        #expect(git.openDiff == nil && !git.isAllowed)
    }

    @Test func aFailedLoadKeepsTheStatusAndClosesTheWrites() async {
        await git.load()
        git.message = "Fix"
        computer.statusError = ComputerGitError.notSent
        await git.load()
        #expect(git.status == computer.current && git.statusProblem == .notSent)
        #expect(git.writeProblem == .oldStatus && !git.canCommit)

        computer.statusError = nil
        await git.load()
        #expect(git.statusProblem == nil && git.canCommit)
    }

    @Test func onlyTheNewestStatusCounts() async {
        computer.holdsStatus = true
        let old = Task { await git.load() }
        await computer.waitUntilStatusIsHeld()
        computer.holdsStatus = false
        computer.current.branch = "new"
        await git.load()
        computer.releaseStatus()
        await old.value
        #expect(git.status?.branch == "new")
    }

    @Test func aPullRequestThatDoesNotLoadDoesNotCloseTheCommit() async {
        computer.pullRequestError = ComputerGitError.refused(.noSignIn)
        await git.load()
        git.message = "Fix"
        #expect(git.pullRequestProblem == .noSignIn && git.canCommit)
    }

    // MARK: - Commit

    @Test func commitsTwoOfThreeFilesWithWhatThePersonSaw() async {
        await git.load()
        #expect(git.chosenFiles.count == 3)
        git.choose(.sample("b.py"), false)
        git.message = "  Fix login\n\nשלום \"world\"\n"
        git.askToCommit(andPush: false)

        let seen = ComputerGitSeen(computer.current)
        let action = ComputerGitAction.commit(
            message: "Fix login\n\nשלום \"world\"", files: chosen("a.py", "c.py"))
        #expect(
            git.question
                == .init(computerName: "Studio", folderName: "app", seen: seen, actions: [action]))
        #expect(seen.folderID == "folder-1" && seen.branch == "fix/login" && seen.commit == "commit-0")
        #expect(seen.remote == "git@github.com:me/app.git")
        #expect(computer.writes.isEmpty)

        await git.confirm()
        #expect(computer.writes == [.init(action: action, seen: seen)] && confirming.asked == computer.writes)
        #expect(git.steps == [.init(action: action, state: .done)])
        #expect(git.message == "" && git.status?.files.map(\.path) == ["b.py"])
        #expect(git.status?.ahead == 1 && git.question == nil && !git.isWriting)
    }

    @Test func aPrivateFileIsNeverInACommit() async {
        let env = ComputerGitFile.hidden(".env")
        computer.current.files = [.sample("a.py"), env]
        await git.load()
        git.choose(env, true)
        #expect(env.isPrivate && !git.isChosen(env))
        await commit()
        #expect(computer.writes.map(\.action) == [.commit(message: "Fix login", files: chosen("a.py"))])

        #expect(git.status?.files == [env])
        git.message = "Only private files"
        #expect(!git.canCommit)
    }

    @Test func aCommitNeedsAMessageAndAFile() async {
        await git.load()
        git.message = " \n"
        #expect(!git.canCommit)
        git.askToCommit(andPush: false)
        #expect(git.question == nil)
        git.message = "Fix"
        #expect(git.canCommit)
        for file in computer.current.files { git.choose(file, false) }
        #expect(!git.canCommit)
    }

    @Test func aChangedFolderIsRefusedAndNeedsANewQuestion() async {
        await git.load()
        computer.current.commit = "agent-commit"
        computer.current.files = [ComputerGitFile(path: "a.py", change: .edited, hash: "other-hash")]
        computer.writeErrors[0] = ComputerGitError.refused(.changed)
        await commit(andPush: true)
        #expect(computer.writes.count == 1 && computer.writes[0].seen.commit == "commit-0")
        #expect(problems == [.changed, nil] && git.steps[1].state == .waiting)
        #expect(git.status == computer.current && git.message == "Fix login" && git.question == nil)

        await commit()
        #expect(computer.writes[1].seen.commit == "agent-commit")
        let files = [ComputerGitChosenFile(path: "a.py", hash: "other-hash")]
        #expect(computer.writes[1].action == .commit(message: "Fix login", files: files))
    }

    @Test func aFileThatTheComputerBlocksIsNeverInACommit() async {
        let blocked = ComputerGitFile(path: "big.bin", change: .added, hash: nil)
        computer.current.files = [.sample("a.py"), blocked]
        await git.load()
        git.choose(blocked, true)
        #expect(!blocked.isPrivate && !git.isChosen(blocked) && git.chosenFiles == chosen("a.py"))
        await git.showDiff(of: "big.bin")
        #expect(git.openDiff?.problem == .changed)
    }

    @Test func oneCommitHasAtMostTwoHundredFiles() async {
        computer.current.files = (0...200).map { .sample("\($0).py") }
        await git.load()
        git.message = "Fix"
        #expect(git.showsFilesLimit && !git.canCommit)
        git.choose(.sample("0.py"), false)
        #expect(!git.showsFilesLimit && git.canCommit)
        computer.current.isCut = true
        await git.load()
        #expect(git.showsFilesLimit && git.canCommit)
    }

    // MARK: - Commit and push

    @Test func pushesTheNewCommitAndAsksForEachWrite() async {
        await git.load()
        await commit(andPush: true)
        #expect(computer.writes.count == 2 && computer.writes[1].action == .push)
        #expect(confirming.asked == computer.writes)
        var seen = computer.writes[0].seen
        seen.commit = "commit-1"
        #expect(computer.writes[1].seen == seen)
        #expect(git.steps.map(\.state) == [.done, .done] && git.status?.ahead == 0)
        #expect(!git.hasCommitWithoutPush && !git.canPushAgain)
    }

    @Test func aPushThatFailsAfterTheCommitOffersPushAgain() async {
        await git.load()
        computer.writeErrors[1] = ComputerGitError.refused(.other)
        await commit(andPush: true)
        #expect(problems == [nil, .other] && git.steps[0].state == .done)
        #expect(git.hasCommitWithoutPush && git.canPushAgain && computer.writes.count == 2)

        git.askToPush()
        #expect(computer.writes.count == 2 && git.question?.seen.commit == "commit-1")
        await git.confirm()
        #expect(computer.writes.map(\.action).filter { $0 == .push }.count == 2)
        #expect(git.steps.map(\.state) == [.done] && !git.hasCommitWithoutPush && !git.canPushAgain)
    }

    @Test func aSecondFailedPushStillSaysThatTheCommitExists() async {
        await git.load()
        computer.writeErrors = [1: ComputerGitError.notSent, 2: ComputerGitError.refused(.noSignIn)]
        await commit(andPush: true)
        git.askToPush()
        await git.confirm()
        #expect(problems == [.noSignIn] && git.hasCommitWithoutPush && git.canPushAgain)
    }

    @Test func noFaceIDForThePushKeepsTheCommitAndSendsNoPush() async {
        await git.load()
        confirming.errors[1] = .cancelled
        await commit(andPush: true)
        #expect(computer.writes.count == 1 && problems == [nil, .notConfirmed] && git.canPushAgain)
    }

    @Test func anotherCommitAfterThePushFailedEndsPushAgain() async {
        await git.load()
        computer.writeErrors[1] = ComputerGitError.refused(.other)
        await commit(andPush: true)
        computer.current.commit = "agent-commit"
        await git.load()
        #expect(!git.canPushAgain && git.canPush)
    }

    // MARK: - A lost answer

    @Test func aLostAnswerLoadsTheStatusAndNeverRepeatsTheWrite() async {
        await git.load()
        computer.lostAnswers = [0]
        await commit(andPush: true)
        #expect(computer.writes.count == 1 && computer.statusReads == 4)
        #expect(problems == [.answerLost, nil] && git.steps[1].state == .waiting)
        #expect(git.status?.commit == "commit-1" && git.status?.files == [])
        #expect(!git.canPushAgain && git.canPush)

        await git.load()
        await git.confirm()
        #expect(computer.writes.count == 1)
    }

    @Test func aLostPushThatWorkedDoesNotOfferPushAgain() async {
        await git.load()
        computer.lostAnswers = [1]
        await commit(andPush: true)
        #expect(problems == [nil, .answerLost] && git.status?.ahead == 0 && !git.canPushAgain)
        #expect(computer.writes.count == 2)
    }

    @Test func aLostAnswerWithNoStatusClosesTheWrites() async {
        await git.load()
        computer.lostAnswers = [0]
        computer.onWrite = { [computer] in computer.statusError = ComputerGitError.notSent }
        await commit()
        #expect(git.writeProblem == .oldStatus && git.message == "Fix login" && computer.writes.count == 1)
    }

    @Test func anUnknownErrorAndAWrongAnswerCountAsALostAnswer() async {
        await git.load()
        computer.writeErrors[0] = CancellationError()
        await commit()
        #expect(problems == [.answerLost])
        computer.results[1] = .done
        await commit(andPush: true)
        #expect(problems == [.answerLost, nil] && computer.writes.count == 2)
    }

    // MARK: - Face ID and the question

    @Test func noFaceIDSendsNothing() async {
        await git.load()
        confirming.errors = [0: .cancelled, 1: .noPasscode]
        await commit()
        #expect(problems == [.notConfirmed] && git.message == "Fix login")
        await commit()
        #expect(problems == [.noPasscode])
        #expect(computer.writes.isEmpty && computer.statusReads == 2)
    }

    @Test func aQuestionThatIsClosedSendsNothing() async {
        await git.load()
        git.message = "Fix"
        git.askToCommit(andPush: false)
        git.cancel()
        await git.confirm()
        #expect(computer.writes.isEmpty && confirming.asked.isEmpty && git.steps.isEmpty)
    }

    @Test func theQuestionKeepsWhatWasOnTheScreen() async {
        await git.load()
        git.message = "Fix"
        git.askToCommit(andPush: false)
        computer.current.commit = "agent-commit"
        computer.current.files[0].hash = "other-hash"
        await git.confirm()
        #expect(computer.writes[0].seen.commit == "commit-0")
        #expect(computer.writes[0].action == .commit(message: "Fix", files: chosen("a.py", "b.py", "c.py")))
    }

    @Test func aSecondWriteWaitsForTheFirst() async {
        computer.current.ahead = 1
        await git.load()
        computer.onWrite = { [git] in
            #expect(git.isWriting && !git.canPush && !git.canCommit && !git.canSwitch(to: "main"))
            #expect(git.steps.map(\.state) == [.running])
            git.askToPush()
            #expect(git.question == nil)
            await git.confirm()
            git.closeSteps()
            #expect(git.steps.count == 1)
        }
        git.askToPush()
        await git.confirm()
        #expect(computer.writes.count == 1)
        git.closeSteps()
        #expect(git.steps.isEmpty)
    }

    @Test func limitsThatChangeWhileFaceIDIsOpenStopTheWrite() async {
        await git.load()
        confirming.onConfirm = { [git] in git.limitsChanged(isAllowed: false) }
        await commit()
        #expect(computer.writes.isEmpty && problems == [.notAllowed])
    }

    @Test func aRefusalThatTheGroupIsOffHidesThePanel() async {
        await git.load()
        computer.writeErrors[0] = ComputerGitError.refused(.notAllowed)
        await commit()
        #expect(!git.isAllowed && problems == [.notAllowed] && computer.statusReads == 2)
    }

    // MARK: - An agent that works

    @Test func anAgentThatWorksClosesEachWrite() async {
        computer.current.isAgentWorking = true
        computer.current.ahead = 1
        await git.load()
        await git.loadBranches()
        git.message = "Fix"
        git.pullRequestDraft.title = "Fix"
        #expect(git.writeProblem == .agentWorks && git.pushProblem == .agentWorks)
        #expect(git.pullProblem == .agentWorks && git.pullRequestBlock == .agentWorks)
        #expect(!git.canCommit && !git.canPush && !git.canPull && !git.canOpenPullRequest)
        #expect(!git.canMakeBranch && !git.canSwitch(to: "main"))
    }

    @Test func anAgentThatStartsWhileTheQuestionIsOpenStopsTheWrite() async {
        await git.load()
        git.message = "Fix"
        git.askToCommit(andPush: false)
        computer.current.isAgentWorking = true
        await git.load()
        await git.confirm()
        #expect(problems == [.agentWorks] && confirming.asked.isEmpty && computer.writes.isEmpty)
    }

    @Test func aRefusalBecauseAnAgentWorksClosesTheButtons() async {
        await git.load()
        computer.current.isAgentWorking = true
        computer.writeErrors[0] = ComputerGitError.refused(.agentWorks)
        await commit()
        #expect(problems == [.agentWorks] && git.writeProblem == .agentWorks && git.message == "Fix login")
    }

    // MARK: - Branches

    @Test func theDefaultBranchNeedsANewBranchFirst() async {
        computer.current = .sample(branch: "main", isDefaultBranch: true, ahead: 1)
        await git.load()
        await git.loadBranches()
        git.message = "Fix"
        git.choose(.sample("b.py"), false)
        #expect(git.needsNewBranch && !git.canCommit && git.pushProblem == .defaultBranch)
        #expect(git.pullRequestBlock == .defaultBranch && git.canPull)
        #expect(computer.pullRequestReads.isEmpty)
        #expect(git.newBranch == "skynet/fix-the-login-bug" && git.canMakeBranch)

        git.askToMakeBranch()
        await git.confirm()
        #expect(computer.writes.map(\.action) == [.makeBranch("skynet/fix-the-login-bug")])
        #expect(computer.writes[0].seen.branch == "main")
        #expect(!git.needsNewBranch && git.status?.branch == "skynet/fix-the-login-bug")
        #expect(git.message == "Fix" && git.chosenFiles == chosen("a.py", "c.py") && git.canCommit)
        #expect(git.branches?.contains("skynet/fix-the-login-bug") == true)
    }

    @Test func aRefusalOfTheDefaultBranchLoadsTheStatus() async {
        await git.load()
        computer.current.isDefaultBranch = true
        computer.writeErrors[0] = ComputerGitError.refused(.defaultBranch)
        await commit()
        #expect(problems == [.defaultBranch] && git.needsNewBranch)
    }

    @Test func aFolderOnNoBranchTakesNoWrite() async {
        computer.current = .sample(branch: nil)
        await git.load()
        git.message = "Fix"
        #expect(!git.needsNewBranch && !git.canCommit && !git.canMakeBranch && !git.canSwitch(to: "main"))
        #expect(git.writeProblem == .noBranch && git.pushProblem == .noBranch && git.pullProblem == .noBranch)
        #expect(computer.pullRequestReads.isEmpty)
    }

    @Test func aMergeThatIsNotFinishedClosesTheWrites() async {
        computer.current.problem = .unfinished
        await git.load()
        git.message = "Fix"
        #expect(git.writeProblem == .unfinished && !git.canCommit && !git.canPull)
        #expect(git.pushProblem == .unfinished && git.pullRequestBlock == .unfinished)
    }

    @Test func aBranchBehindItsRemoteIsPulledFirst() async {
        computer.current.behind = 2
        await git.load()
        git.message = "Fix"
        #expect(git.canCommit && !git.canCommitAndPush && git.pushAfterCommitProblem == .pullFirst && git.canPull)
        computer.current.ahead = 1
        await git.load()
        #expect(git.pushProblem == .notFastForward)
    }

    @Test func searchesAndSwitches() async {
        await git.load()
        await git.loadBranches()
        #expect(git.foundBranches == ["main", "fix/login"])
        git.branchSearch = " LOG "
        #expect(git.foundBranches == ["fix/login"])
        #expect(!git.canSwitch(to: "fix/login"))
        git.askToSwitch(to: "fix/login")
        #expect(git.question == nil)
        git.askToSwitch(to: "main")
        await git.confirm()
        #expect(computer.writes.map(\.action) == [.switchBranch("main")] && git.status?.branch == "main")
    }

    @Test func aSwitchWithConflictsKeepsTheWork() async {
        await git.load()
        computer.writeErrors[0] = ComputerGitError.refused(.conflicts)
        git.askToSwitch(to: "main")
        await git.confirm()
        #expect(problems == [.conflicts] && git.status?.branch == "fix/login" && git.status?.files.count == 3)
    }

    @Test func aCommitWithUnsolvedConflictsDoesNotAskForACommit() async {
        await git.load()
        git.message = "Fix"
        computer.writeErrors[0] = ComputerGitError(.refused(code: "failed", reason: "conflicts"))
        git.askToCommit(andPush: false)
        await git.confirm()
        #expect(problems.map { $0?.textKey } == ["mobile.computer_git.problem.unsolved_conflicts"])
    }

    @Test func aPullOverLocalChangesDoesNotSpeakOfAnotherBranch() async {
        await git.load()
        computer.writeErrors[0] = ComputerGitError(.refused(code: "failed", reason: "conflicts"))
        git.askToPull()
        await git.confirm()
        #expect(problems.map { $0?.textKey } == ["mobile.computer_git.problem.pull_conflicts"])
    }

    @Test func branchesThatDoNotLoadKeepTheOldList() async {
        await git.load()
        await git.loadBranches()
        computer.branchesError = ComputerGitError.answerLost
        await git.loadBranches()
        #expect(git.branches == ["main", "fix/login"] && git.branchesProblem == .answerLost)
    }

    @Test func aTypedBranchNameIsChecked() async {
        await git.load()
        await git.loadBranches()
        for name in ["", "-f", "main", "a b", "a..b"] {
            git.newBranch = name
            git.askToMakeBranch()
            #expect(!git.canMakeBranch && git.question == nil)
        }
        git.newBranch = "fix/2"
        #expect(git.canMakeBranch)
    }

    // MARK: - The remote

    @Test func noSignInOnTheComputerStopsThePush() async {
        computer.current.ahead = 1
        await git.load()
        computer.writeErrors[0] = ComputerGitError.refused(.noSignIn)
        git.askToPush()
        await git.confirm()
        #expect(problems == [.noSignIn] && git.canPush && computer.writes.count == 1)
    }

    @Test func pullsAndPushesOnlyWhenThereIsARemote() async {
        await git.load()
        #expect(git.pushProblem == .nothingToPush && git.canPull)
        computer.current.ahead = nil
        computer.current.behind = nil
        await git.load()
        // The branch can follow a remote branch with another name, and only the computer knows that.
        #expect(git.canPush && git.canPull && git.pullRequestBlock == .notPushed)
        computer.current.remote = nil
        await git.load()
        git.message = "Fix"
        #expect(git.pushProblem == .noRemote && git.pullProblem == .noRemote && git.pullRequestBlock == .noRemote)
        #expect(git.canCommit && !git.canCommitAndPush)
        git.askToCommit(andPush: true)
        #expect(git.question == nil)
    }

    @Test func aPullThatIsNotFastForwardSaysSo() async {
        await git.load()
        computer.writeErrors[0] = ComputerGitError.refused(.notFastForward)
        git.askToPull()
        await git.confirm()
        #expect(computer.writes.map(\.action) == [.pull] && problems == [.notFastForward])
    }

    // MARK: - Pull request

    @Test func opensADraftPullRequestAndShowsItsLink() async {
        await git.load()
        #expect(git.pullRequestDraft.isDraft && git.pullRequestBase == "main" && !git.canOpenPullRequest)
        git.pullRequestDraft.title = "Fix login"
        git.pullRequestDraft.text = "שלום\nworld"
        git.askToOpenPullRequest()
        await git.confirm()
        #expect(
            computer.writes.map(\.action) == [
                .openPullRequest(title: "Fix login", text: "שלום\nworld", base: "main", isDraft: true)
            ])
        #expect(git.pullRequest?.link?.absoluteString == "https://github.com/me/app/pull/7")
        #expect(git.pullRequestDraft == .init() && !git.canOpenPullRequest)
    }

    @Test func aPullRequestThatGitHubRefusesSaysSo() async {
        await git.load()
        git.pullRequestDraft.title = "Fix login"
        computer.writeErrors[0] = ComputerGitError(.refused(code: "failed", reason: "pull_request_failed"))
        git.askToOpenPullRequest()
        await git.confirm()
        #expect(problems.map { $0?.textKey } == ["mobile.computer_git.problem.pull_request_not_confirmed"])
        #expect(git.pullRequestDraft.title == "Fix login")
    }

    @Test func aLostAnswerFindsThePullRequestThatIsThere() async {
        await git.load()
        git.pullRequestDraft.title = "Fix login"
        computer.lostAnswers = [0]
        git.askToOpenPullRequest()
        await git.confirm()
        #expect(problems == [.answerLost] && git.pullRequest?.number == 7 && !git.canOpenPullRequest)
        #expect(computer.writes.count == 1)
    }

    @Test func aPullRequestNeedsAPushedBranchAndAnotherBase() async {
        computer.current.ahead = 1
        await git.load()
        git.pullRequestDraft.title = "Fix login"
        #expect(git.pullRequestBlock == .notPushed && !git.canOpenPullRequest)
        computer.current.ahead = 0
        await git.load()
        #expect(git.canOpenPullRequest)
        git.pullRequestBase = "fix/login"
        #expect(!git.canOpenPullRequest)
    }

    @Test func aRepositoryThatIsNotOnGitHubCanPushOnly() async {
        computer.current.isOnGitHub = false
        await git.load()
        #expect(git.pullRequestBlock == .notOnGitHub && computer.pullRequestReads.isEmpty)
        computer.current.ahead = 1
        await git.load()
        git.askToPush()
        await git.confirm()
        #expect(git.steps.map(\.state) == [.done])
    }

    @Test func onlyAWebAddressIsALink() {
        var pullRequest = ComputerGitPullRequest.sample()
        for address in ["javascript:alert(1)", "http://github.com/a", "https:", "file:///etc/passwd", ""] {
            pullRequest.address = address
            #expect(pullRequest.link == nil)
        }
    }

    // MARK: - Changes while something waits

    @Test func anAgentThatStartsWhileFaceIDIsOpenStopsEachWrite() async {
        computer.current.ahead = 1
        await git.load()
        await git.loadBranches()
        confirming.onConfirm = { [git, computer] in
            computer.current.isAgentWorking = true
            await git.load()
        }
        for ask in [git.askToPush, git.askToPull, git.askToMakeBranch] {
            ask()
            #expect(git.question != nil)
            await git.confirm()
            #expect(problems == [.agentWorks] && computer.writes.isEmpty)
            computer.current.isAgentWorking = false
            await git.load()
        }
        #expect(confirming.asked.count == 3)
    }

    @Test func aFileThatWasOffIsOnAgainAfterTheCommit() async {
        await git.load()
        git.choose(.sample("b.py"), false)
        await commit()
        #expect(git.chosenFiles == chosen("b.py"))
    }

    @Test func aFileThatLeavesTheListLosesItsSwitch() async {
        await git.load()
        git.choose(.sample("b.py"), false)
        computer.current.files = [.sample("a.py")]
        await git.load()
        computer.current.files.append(.sample("b.py"))
        await git.load()
        #expect(git.chosenFiles == chosen("a.py", "b.py"))
    }

    @Test func aRefusedCommitKeepsTheSwitches() async {
        await git.load()
        git.choose(.sample("b.py"), false)
        computer.current.commit = "agent-commit"
        computer.writeErrors[0] = ComputerGitError.refused(.changed)
        await commit()
        #expect(git.chosenFiles == chosen("a.py", "c.py"))
    }

    @Test func aFolderThatChangedUnderTheQuestionStopsTheWrite() async {
        let changes: [(FakeGitComputer) -> Void] = [
            { $0.current.commit = "agent-commit" }, { $0.current.branch = "other" },
            { $0.current.remoteKey = "other-remote" }, { $0.current.files[0].hash = "other-hash" },
            { $0.current.files[0].hash = nil }, { $0.current.files.removeFirst() },
        ]
        for change in changes {
            computer.current = .sample()
            await git.load()
            git.message = "Fix"
            git.askToCommit(andPush: false)
            change(computer)
            await git.load()
            await git.confirm()
            #expect(problems == [.changed])
        }
        #expect(confirming.asked.isEmpty && computer.writes.isEmpty)
    }

    @Test func aFolderThatChangedWhileFaceIDIsOpenStopsTheWrite() async {
        await git.load()
        confirming.onConfirm = { [git, computer] in
            computer.current.branch = "other"
            await git.load()
        }
        await commit()
        #expect(problems == [.changed] && computer.writes.isEmpty)
    }

    @Test func aNewCommitBeforeThePushStopsThePush() async {
        await git.load()
        confirming.onConfirm = { [git, computer, confirming] in
            guard confirming.asked.count == 2 else { return }
            computer.current.commit = "agent-commit"
            await git.load()
        }
        await commit(andPush: true)
        #expect(problems == [nil, .changed] && computer.writes.count == 1)
        #expect(git.hasCommitWithoutPush && !git.canPushAgain)
    }

    @Test func anOldStatusThatComesAfterTheCommitDoesNotStopThePush() async {
        await git.load()
        computer.holdsStatus = true
        let old = Task { await git.load() }
        await computer.waitUntilStatusIsHeld()
        confirming.onConfirm = { [computer, confirming] in
            guard confirming.asked.count == 2 else { return }
            computer.releaseStatus()
            await old.value
        }
        await commit(andPush: true)
        #expect(git.steps.map(\.state) == [.done, .done] && git.status?.commit == "commit-1")
    }

    @Test func aWriteWhoseTaskIsCancelledLeavesTheWritesClosed() async {
        computer.current.ahead = 1
        await git.load()
        computer.onWrite = { [computer] in
            withUnsafeCurrentTask { $0?.cancel() }
            computer.statusError = CancellationError()
        }
        git.askToPush()
        await Task { await git.confirm() }.value
        #expect(computer.writes.count == 1 && git.writeProblem == .oldStatus && !git.isWriting)
    }

    @Test func aCancelledReadDoesNotDropAnEarlierOne() async {
        await git.load()
        computer.holdsStatus = true
        computer.current.isAgentWorking = true
        let first = Task { await git.load() }
        await computer.waitUntilStatusIsHeld()
        computer.statusError = CancellationError()
        let second = Task { await git.load() }
        second.cancel()
        await second.value
        computer.releaseStatus()
        await first.value
        #expect(git.writeProblem == .agentWorks)
    }

    @Test func aReadThatTheScreenCancelsIsNotAnError() async {
        await git.load()
        await git.loadBranches()
        computer.statusError = CancellationError()
        computer.branchesError = CancellationError()
        let read = Task {
            await git.load()
            await git.loadBranches()
        }
        read.cancel()
        await read.value
        #expect(git.statusProblem == nil && git.branchesProblem == nil && git.writeProblem == nil)
    }

    @Test func limitsThatGoOffDuringAWriteLeaveNoPullRequestBehind() async {
        await git.load()
        git.pullRequestDraft.title = "Fix login"
        computer.onWrite = { [git] in git.limitsChanged(isAllowed: false) }
        git.askToOpenPullRequest()
        await git.confirm()
        #expect(git.steps.map(\.state) == [.done] && git.pullRequest == nil && git.status == nil)
    }

    @Test func aPullRequestIsNotShownOnAnotherBranch() async {
        await git.load()
        git.pullRequestDraft.title = "Fix login"
        computer.onWrite = { [git, computer] in
            computer.current.branch = "other"
            await git.load()
            computer.statusError = ComputerGitError.notSent
        }
        git.askToOpenPullRequest()
        await git.confirm()
        #expect(git.status?.branch == "other" && git.pullRequest == nil)
    }

    @Test func pushAgainIsOnlyForTheBranchOfTheCommit() async {
        await git.load()
        computer.writeErrors[1] = ComputerGitError.refused(.other)
        await commit(andPush: true)
        #expect(git.canPushAgain)
        computer.current.branch = "other"
        await git.load()
        #expect(!git.canPushAgain)
    }

    @Test func thePullRequestDraftBelongsToItsBranch() async {
        await git.load()
        git.pullRequestDraft.title = "Fix login"
        git.pullRequestBase = "release"
        await git.load()
        #expect(git.pullRequestDraft.title == "Fix login")
        git.limitsChanged(isAllowed: false)
        git.limitsChanged(isAllowed: true)
        computer.current.branch = "other"
        await git.load()
        #expect(git.pullRequestDraft == .init() && git.pullRequestBase == "main")
    }

    @Test func aRestartOfTheComputerKeepsThePullRequestDraft() async {
        await git.load()
        git.pullRequestDraft = .init(title: "Fix login", text: "Why", base: "release", isDraft: false)
        let draft = git.pullRequestDraft
        computer.restart()
        await git.load()
        #expect(git.pullRequestDraft == draft && git.status?.remoteKey == computer.current.remoteKey)
        computer.restart()
        computer.current.remote = "git@github.com:me/other.git"
        await git.load()
        #expect(git.pullRequestDraft == .init())
    }

    @Test func aRestartOfTheComputerStopsAnOpenQuestion() async {
        await git.load()
        git.message = "Fix"
        git.askToCommit(andPush: false)
        computer.restart()
        await git.load()
        await git.confirm()
        #expect(problems == [.changed] && confirming.asked.isEmpty)
    }

    @Test func aBranchChangeBetweenTheReadsShowsThePullRequestOfTheNewBranch() async {
        await git.load()
        git.pullRequestDraft.title = "Fix login"
        let other = ComputerGitPullRequest.sample(title: "Other")
        computer.onPullRequest = { [computer] in
            computer.current.branch = "other"
            computer.pullRequest = other
        }
        await git.load()
        #expect(git.status?.branch == "other" && git.pullRequest == other && git.pullRequestDraft == .init())
        #expect(computer.pullRequestReads == ["fix/login", "fix/login", "other"])
    }

    @Test func aBranchChangeBetweenTheReadsDoesNotShowItsPullRequestOnTheOldBranch() async {
        await git.load()
        git.pullRequestDraft.title = "Fix login"
        computer.onPullRequest = { [computer] in
            computer.pullRequest = .sample(title: "Other")
            computer.statusError = ComputerGitError.notSent
        }
        await git.load()
        #expect(git.status?.branch == "fix/login" && git.pullRequest == nil && git.pullRequestProblem == .notSent)
        #expect(git.pullRequestDraft.title == "Fix login")
    }

    @Test func aBusyComputerKeepsThePanelOpen() async {
        await git.load()
        computer.statusError = ComputerGitError(.refused(code: "not_allowed", reason: "busy"))
        await git.load()
        #expect(git.isAllowed && git.status != nil && git.statusProblem == .computerBusy)
        computer.statusError = nil
        await git.load()
        #expect(git.statusProblem == nil && git.canPull)
        computer.writeErrors[0] = ComputerGitError(.refused(code: "not_allowed", reason: "busy"))
        git.askToPull()
        await git.confirm()
        #expect(problems == [.computerBusy] && git.isAllowed && git.canPull)
    }

    @Test(arguments: [
        ("Fix\nlogin", "", ComputerGitProblem.badTitle), ("Fix\r\nlogin", "", .badTitle), ("Fix\tlogin", "", .badTitle),
        ("Fix", "a\u{1B}b", .badText), ("Fix", "a\rb", .badText),
        (String(repeating: "x", count: 257), "", .longTitle), ("Fix", String(repeating: "x", count: 60_001), .longText),
        // One letter on the screen, and two characters for the computer.
        (String(repeating: "e\u{301}", count: 129), "", .longTitle),
    ])
    func aPullRequestTextThatTheComputerRefusesAsksForNoFaceID(
        title: String, text: String, problem: ComputerGitProblem
    ) async {
        await git.load()
        git.pullRequestDraft.title = title
        git.pullRequestDraft.text = text
        #expect(git.pullRequestTextProblem == problem && !git.canOpenPullRequest)
        git.askToOpenPullRequest()
        #expect(git.question == nil)
    }

    @Test func takesTheLongestTextsOfTheComputer() async {
        await git.load()
        git.pullRequestDraft.title = "\n" + String(repeating: "x", count: 256) + "\n"
        let half = String(repeating: "x", count: 29_999)
        git.pullRequestDraft.text = half + "\r\n\t" + half
        #expect(git.pullRequestTextProblem == nil && git.canOpenPullRequest)
        git.message = String(repeating: "x", count: 20_000)
        #expect(git.messageProblem == nil && git.canCommit)
        git.message += "x"
        #expect(git.messageProblem == .longMessage && !git.canCommit)
        git.message = "a\u{0}b"
        #expect(git.messageProblem == .badText && !git.canCommit)
    }

    @Test func aTextThatDoesNotFitInOneCommandAsksForNoFaceID() async {
        await git.load()
        git.pullRequestDraft.title = "Fix"
        git.pullRequestDraft.text = String(repeating: "\u{1F600}", count: 60_000)
        git.askToOpenPullRequest()
        await git.confirm()
        #expect(problems == [.tooLarge] && confirming.asked.isEmpty && computer.writes.isEmpty)
        #expect(git.pullRequestDraft.title == "Fix")
    }

    @Test func theDraftOfAPullRequestThatIsThereIsGone() async {
        await git.load()
        git.pullRequestDraft.title = "Fix login"
        computer.lostAnswers = [0]
        git.askToOpenPullRequest()
        await git.confirm()
        #expect(git.pullRequest?.state == .open && git.pullRequestDraft == .init())
    }

    @Test func textThatIsTypedDuringTheCommitStays() async {
        await git.load()
        computer.onWrite = { [git] in git.message = "Next" }
        await commit()
        #expect(git.message == "Next")
    }

    @Test func aLostAnswerToANewBranchGivesANewSuggestion() async {
        await git.load()
        await git.loadBranches()
        git.newBranch = "fix/2"
        computer.lostAnswers = [0]
        git.askToMakeBranch()
        await git.confirm()
        #expect(git.status?.branch == "fix/2" && git.newBranch == "skynet/fix-the-login-bug")
    }
}
