import Observation

/// Asks for the consent before the first prompt. Each screen that starts model work has its own prompt, and all
/// share the model of the session:
///
///     @State var consent: AIConsentPrompt  // AIConsentPrompt(model: session.consent)
///     .aiConsentSheet(consent)
///     guard await consent.requireConsent() else { return }  // Keep the draft.
///
/// When a route still answers `ai_consent.required`, ask one more time with `wasRefused`.
@MainActor @Observable
final class AIConsentPrompt {
    let model: AIConsentModel
    /// The sheet is open.
    private(set) var isPresented = false

    @ObservationIgnored private var waiting: [Int: CheckedContinuation<Bool, Never>] = [:] {
        didSet { model.asking[ObjectIdentifier(self)] = waiting.isEmpty ? nil : self }
    }
    @ObservationIgnored private var lastID = 0
    /// Goes up when nobody can answer any more. A question that still loads must not open after that.
    @ObservationIgnored private var ends = 0

    init(model: AIConsentModel) {
        self.model = model
    }

    /// Returns at once when the person allowed it before. If not, it shows the sheet and waits for the choice.
    func requireConsent(wasRefused: Bool = false) async -> Bool {
        let end = ends
        if wasRefused { model.wasRefused() }
        if !model.isAccepted, !model.isOver { await model.load() }
        if model.isOver { return false }
        if model.isAccepted { return true }
        guard end == ends else { return false }
        lastID += 1
        let id = lastID
        return await withTaskCancellationHandler {
            await withCheckedContinuation { continuation in
                guard !Task.isCancelled else { return continuation.resume(returning: false) }
                waiting[id] = continuation
                isPresented = true
            }
        } onCancel: {
            Task { @MainActor in self.cancel(id) }
        }
    }

    func allow() async {
        await model.accept()
        closeIfAccepted()
    }

    func retry() async {
        await model.load()
        closeIfAccepted()
    }

    /// The button, and each other way to close the sheet.
    func notNow() {
        // The choice "Allow" is on its way to the server.
        guard !model.isSaving else { return }
        close(false)
    }

    /// The screen or the session is gone. Each send that waits ends, also when an "Allow" is on its way.
    func end() {
        ends += 1
        close(false)
    }

    private func closeIfAccepted() {
        if model.isAccepted { close(true) }
    }

    private func close(_ isAllowed: Bool) {
        isPresented = false
        let all = waiting.values
        waiting = [:]
        for continuation in all { continuation.resume(returning: isAllowed) }
    }

    private func cancel(_ id: Int) {
        guard let continuation = waiting.removeValue(forKey: id) else { return }
        continuation.resume(returning: false)
        if waiting.isEmpty { isPresented = false }
    }
}
