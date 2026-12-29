import Foundation
import Observation
import SkynetCore

/// The model, the modes and the plan of one computer chat.
///
/// Nothing here sends a command again, and each command goes out only while the chat is still as
/// the person saw it.
@MainActor
@Observable
final class ComputerControls {
    /// A wider mode that the person must confirm.
    struct Question: Equatable {
        let from: ComputerChatMode
        let to: ComputerChatMode
    }

    /// The last state. A failed load keeps it.
    private var loaded: ComputerControlsState?
    /// The phone does not know the present state: the last load failed, or an answer got lost.
    private(set) var isOld = false
    private(set) var isWorking = false
    /// The result of the last command. A load does not remove it.
    private(set) var problem: ComputerControlsProblem?
    private(set) var question: Question?
    /// It stays until the computer has it.
    var feedback = ""
    private var pickedPlanMode: ComputerChatMode?

    @ObservationIgnored private let computer: any ComputerControlling
    @ObservationIgnored private let confirming: any ComputerControlsConfirming
    /// Only the answer to the newest read counts.
    @ObservationIgnored private var read = 0

    init(computer: any ComputerControlling, confirming: any ComputerControlsConfirming) {
        self.computer = computer
        self.confirming = confirming
    }

    // MARK: - State

    /// Nothing until the first state is here, and while the computer does not allow the controls.
    var state: ComputerControlsState? { computer.access == nil ? nil : loaded }

    /// The model of the next turn, when the computer still lists it.
    var model: ComputerControlModel? { state.flatMap { state in state.models.first { $0.id == state.settings.model } } }

    /// Why every change is closed now.
    var block: ComputerControlsProblem? {
        guard let access = computer.access else { return .notAllowed }
        if !access.isConnected { return .offline }
        return isOld || loaded == nil ? .oldState : nil
    }

    /// Why the person cannot answer the plan now.
    var planBlock: ComputerControlsProblem? {
        block ?? (computer.access?.hasConsent == false ? .noConsent : nil)
    }

    /// Why the person cannot approve this plan now. Nobody approves on a phone what the phone cannot show.
    func approveBlock(_ plan: ComputerProposedPlan) -> ComputerControlsProblem? {
        planBlock ?? (plan.isComplete ? nil : .planTooLong)
    }

    /// Why the person cannot send feedback now. The turn runs in the mode of the chat.
    var feedbackBlock: ComputerControlsProblem? {
        planBlock ?? (loaded.map { isAboveLimit($0.settings.mode) } == true ? .modeAboveLimit : nil)
    }

    /// The modes that the model has. A mode above the limit is there too, so that the screen can say why.
    /// A chat whose model is gone can only go down. A chat with no model of its own has the default model.
    var modes: [ComputerChatMode] {
        if let model { return model.modes }
        guard let settings = loaded?.settings, settings.model != nil else { return ComputerChatMode.allCases }
        return ComputerChatMode.allCases.filter { $0 <= settings.mode }
    }

    func isAboveLimit(_ mode: ComputerChatMode) -> Bool { mode > (computer.access?.highestMode ?? .supervised) }

    /// The mode for the work of the plan: the mode of the chat until the person picks one, up to the limit.
    var planMode: ComputerChatMode {
        get {
            let open = modes.filter { !isAboveLimit($0) }
            let wanted = pickedPlanMode ?? loaded?.settings.mode ?? .supervised
            return open.last { $0 <= wanted } ?? open.first ?? .supervised
        }
        set { pickedPlanMode = newValue }
    }

    /// Call it when the panel opens, and when the turn, the mode or the limits changed.
    func load() async {
        read += 1
        let read = read
        guard computer.access != nil else {
            // The computer took the permission back, so the phone keeps nothing.
            loaded = nil
            question = nil
            problem = nil
            feedback = ""
            return
        }
        do {
            let state = try await computer.state()
            guard read == self.read else { return }
            if state.plan != loaded?.plan { pickedPlanMode = nil }
            loaded = state
            isOld = false
            if question?.from != state.settings.mode { question = nil }
        } catch {
            guard read == self.read else { return }
            isOld = true
        }
    }

    func closeProblem() { problem = nil }

    // MARK: - Settings

    func canChange(_ change: ComputerControlChange) -> Bool { !isWorking && block == nil && isPossible(change) }

    /// Changes a setting for the next turn. A wider mode only asks: `confirmQuestion` sends it.
    func change(_ change: ComputerControlChange) async {
        guard canChange(change), let settings = loaded?.settings, !settings.has(change) else { return }
        if case .mode(let mode) = change, mode > settings.mode {
            problem = nil
            question = Question(from: settings.mode, to: mode)
            return
        }
        await send(.openKey) {
            self.block ?? (self.isPossible(change) && !self.widens(change) ? nil : .changed)
        } command: {
            try await self.computer.change(change)
        }
    }

    func cancelQuestion() { question = nil }

    /// Asks with Face ID, then sends the wider mode. Call it only from the confirmation of this question.
    func confirmQuestion(_ question: Question) async {
        self.question = nil
        await send(.askAgain) {
            if let block = self.block { return block }
            if self.isAboveLimit(question.to) { return .modeAboveLimit }
            return self.loaded?.settings.mode == question.from && self.isPossible(.mode(question.to)) ? nil : .changed
        } command: {
            try await self.computer.change(.mode(question.to))
        }
    }

    private func widens(_ change: ComputerControlChange) -> Bool {
        guard case .mode(let mode) = change, let settings = loaded?.settings else { return false }
        return mode > settings.mode
    }

    private func isPossible(_ change: ComputerControlChange) -> Bool {
        switch change {
        case .model(let id): loaded?.models.contains { $0.id == id } == true
        case .effort(let level): level.map { model?.efforts.contains($0) == true } ?? true
        case .fastAnswers(let isOn): !isOn || model?.hasFastAnswers == true
        case .planMode(let isOn): !isOn || model?.hasPlanMode == true
        case .mode(let mode): modes.contains(mode) && !isAboveLimit(mode)
        }
    }

    // MARK: - Plan

    /// Starts the work of a plan. The plan and the mode are the ones on the screen.
    func approve(_ plan: ComputerProposedPlan, mode: ComputerChatMode) async {
        let isDone = await send(.askAgain) {
            if let block = self.approveBlock(plan) { return block }
            if self.loaded?.plan != plan { return .oldPlan }
            return self.isAboveLimit(mode) ? .modeAboveLimit : self.modes.contains(mode) ? nil : .notSupported
        } command: {
            try await self.answered(self.computer.approve(plan, mode: mode))
        }
        if isDone { pickedPlanMode = nil }
    }

    var canRevise: Bool { !isWorking && feedbackBlock == nil && !trimmedFeedback.isEmpty }

    /// Sends the feedback. The agent then makes a new plan.
    func revise(_ plan: ComputerProposedPlan) async {
        let written = feedback
        let text = trimmedFeedback
        guard !text.isEmpty else { return }
        let mode = loaded?.settings.mode
        let isDone = await send(mode == .supervised ? .openKey : .askAgain) {
            if let block = self.feedbackBlock { return block }
            if self.loaded?.plan != plan { return .oldPlan }
            return self.loaded?.settings.mode == mode ? nil : .changed
        } command: {
            try await self.answered(self.computer.revise(plan, feedback: text))
        }
        if isDone, feedback == written { feedback = "" }
    }

    /// Closes the plan before the next load, so that no second answer goes out.
    private func answered(_ settings: ComputerControlSettings) -> ComputerControlSettings {
        loaded?.plan = nil
        return settings
    }

    private var trimmedFeedback: String { feedback.trimmingCharacters(in: .whitespacesAndNewlines) }

    // MARK: - Sending

    /// Asks the person, then sends one time. `obstacle` runs before the question and after it.
    @discardableResult
    private func send(
        _ confirmation: ComputerControlsConfirmation, unless obstacle: () -> ComputerControlsProblem?,
        command: () async throws -> ComputerControlSettings
    ) async -> Bool {
        guard !isWorking else { return false }
        problem = obstacle()
        guard problem == nil else { return false }
        isWorking = true
        do {
            try await confirming.confirm(confirmation)
        } catch {
            isWorking = false
            problem = ComputerControlsProblem(confirming: error)
            return false
        }
        problem = obstacle()
        guard problem == nil else {
            isWorking = false
            return false
        }
        var isDone = false
        do {
            let settings = try await command()
            loaded?.settings = settings
            isDone = true
        } catch {
            problem = ComputerControlsProblem(error)
            if problem == .answerLost { isOld = true }
        }
        isWorking = false
        // A read from before the command does not know what it did.
        await load()
        return isDone
    }
}

extension ComputerControlSettings {
    fileprivate func has(_ change: ComputerControlChange) -> Bool {
        switch change {
        case .model(let id): model == id
        case .effort(let level): effort == level
        case .fastAnswers(let isOn): isFast == isOn
        case .mode(let mode): self.mode == mode
        case .planMode(let isOn): isPlanning == isOn
        }
    }
}
