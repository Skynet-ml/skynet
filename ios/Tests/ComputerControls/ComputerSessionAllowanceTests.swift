import SkynetCore
import Testing

@testable import Skynet

@MainActor
@Suite struct ComputerSessionAllowanceTests {
    let computer = FakeControlsComputer()
    let faceID = FakeControlsConfirming()
    let allowance: ComputerSessionAllowance
    let request = ComputerChatApproval.sample()

    init() {
        allowance = ComputerSessionAllowance(computer: computer, confirming: faceID)
        computer.waiting = [request]
    }

    @Test func itNeedsTwoTapsAndFaceID() async {
        await allowance.confirm(request)
        #expect(computer.sent.isEmpty)
        allowance.ask(request)
        #expect(allowance.asked == request)
        #expect(computer.sent.isEmpty && faceID.asked.isEmpty)
        await allowance.confirm(request)
        #expect(faceID.asked == [.askAgain])
        #expect(computer.sent == [.allow(request)])
        #expect(allowance.asked == nil && allowance.sending == nil && allowance.failure == nil)
    }

    @Test func itIsOfferedOnlyWhenTheComputerAllowsIt() {
        #expect(allowance.isOffered(request))
        #expect(!allowance.isOffered(.sample("c2")))
        // The same call with another command is another request.
        #expect(!allowance.isOffered(.sample(text: "make deploy")))
        for other in [ComputerChatApproval.sample("c3", reach: nil), .sample("c4", text: nil)] {
            computer.waiting.append(other)
            #expect(!allowance.isOffered(other))
        }
        computer.access?.allowsSessionApproval = false
        #expect(!allowance.isOffered(request))
        allowance.ask(request)
        #expect(allowance.asked == nil)
        computer.access = ComputerControlsAccess(hasConsent: false, highestMode: .auto, allowsSessionApproval: true)
        #expect(!allowance.isOffered(request))
        computer.access = nil
        #expect(!allowance.isOffered(request))
    }

    @Test func aHelperOnAnotherCLIHasItsOwnReach() throws {
        let forgets = ComputerChatApproval.helper("h1", reach: nil)
        let remembers = ComputerChatApproval.helper("h2", reach: .action)
        #expect(forgets.subagent == "Reviewer")
        computer.waiting = [request, forgets, remembers]
        #expect(allowance.isOffered(request) && !allowance.isOffered(forgets) && allowance.isOffered(remembers))
        #expect(remembers.reachKey == "mobile.computer_controls.session.reach.action")
        allowance.ask(forgets)
        #expect(allowance.asked == nil)
    }

    @Test func aCancelSendsNothing() async {
        allowance.ask(request)
        allowance.cancel()
        await allowance.confirm(request)
        faceID.error = ComputerControlsConfirmError.cancelled
        allowance.ask(request)
        await allowance.confirm(request)
        #expect(allowance.failure == .init(request: request, problem: .notConfirmed))
        #expect(computer.sent.isEmpty)
    }

    @Test(arguments: [ComputerControlsProblem.notWaiting, .sessionOff, .offline, .notAllowed])
    func aChangeDuringFaceIDSendsNothing(problem: ComputerControlsProblem) async {
        allowance.ask(request)
        faceID.questions.isOn = true
        let confirming = Task { await allowance.confirm(request) }
        await faceID.questions.waitFor()
        #expect(allowance.sending == request)
        switch problem {
        case .notWaiting: computer.waiting = [.sample(text: "make deploy")]
        case .sessionOff: computer.access?.allowsSessionApproval = false
        case .offline: computer.access?.isConnected = false
        default: computer.access = nil
        }
        faceID.questions.release()
        await confirming.value
        #expect(allowance.failure == .init(request: request, problem: problem))
        #expect(computer.sent.isEmpty)
    }

    @Test func theReasonStaysWhenTheCardIsGone() async {
        computer.losesAnswer = true
        allowance.ask(request)
        await allowance.confirm(request)
        #expect(!computer.isWaiting(request))
        #expect(allowance.failure == .init(request: request, problem: .answerLost))
        #expect(computer.sent.count == 1)
        allowance.closeFailure()
        #expect(allowance.failure == nil)
    }

    @Test func oneRequestAtATime() async {
        let other = ComputerChatApproval.sample("c2")
        computer.waiting.append(other)
        computer.commands.isOn = true
        allowance.ask(request)
        let confirming = Task { await allowance.confirm(request) }
        await computer.commands.waitFor()
        #expect(!allowance.isOffered(other))
        allowance.ask(other)
        #expect(allowance.asked == nil)
        computer.commands.release()
        await confirming.value
        #expect(allowance.isOffered(other))
    }
}
