import Foundation
import Observation
import SkynetCore

/// The consent of the signed-in person to outside AI services. It stays in memory only, and the server decides.
@MainActor @Observable
final class AIConsentModel {
    /// The version of the text that this app holds, the `mobile.consent.` strings. Raise it with
    /// `AI_CONSENT_TEXT_VERSION` on the server.
    nonisolated static let textVersion = 1

    enum Status: Equatable {
        /// There is no answer yet.
        case unknown
        case accepted
        /// `version` is the one that the server wants.
        case notAccepted(version: Int)
        /// The server wants a text that is newer than the one in this app.
        case updateRequired
    }

    private(set) var status = Status.unknown
    private(set) var failure: RequestFailure?
    private(set) var isSaving = false

    var isAccepted: Bool { status == .accepted }

    /// The person is signed out, so no send can go on.
    private(set) var isOver = false
    /// The prompts with a send that waits for the choice.
    @ObservationIgnored var asking: [ObjectIdentifier: AIConsentPrompt] = [:]

    private let client: SignedInClient
    private var loads = AnswerOrder()
    /// Goes up when a choice starts and when it ends. A load that a choice overlaps can hold the state before it.
    private var changes = 0

    init(client: SignedInClient) {
        self.client = client
    }

    /// Call it when the session ends. A send that waits forever would keep the session in memory.
    func end() {
        isOver = true
        for prompt in asking.values { prompt.end() }
    }

    func load() async {
        let number = loads.start()
        let change = changes
        failure = nil
        do {
            let new = try await answer(.readAIConsent)
            guard change == changes, loads.accepts(number) else { return }
            show(new)
        } catch {
            if Task.isCancelled || change != changes || !loads.accepts(number) { return }
            failure = RequestFailure(thrown: error)
        }
    }

    /// Stores the consent to the text on the screen.
    func accept() async {
        // A server that wants an older text than this one gets its own version, so it asks again later.
        guard case .notAccepted(let version) = status else { return }
        await save(.acceptAIConsent(version: version))
    }

    func withdraw() async {
        await save(.withdrawAIConsent)
    }

    /// Call it when a route answers `ai_consent.required`: another device took the consent back, or the text is new.
    func wasRefused() {
        guard !isSaving else { return }
        changes += 1
        status = .unknown
    }

    private func save(_ request: SessionRequest) async {
        guard !isSaving else { return }
        isSaving = true
        changes += 1
        failure = nil
        var isOutdated = false
        do {
            show(try await answer(request))
        } catch is Outdated {
            isOutdated = true
        } catch {
            if !Task.isCancelled { failure = RequestFailure(thrown: error) }
        }
        changes += 1
        isSaving = false
        if isOutdated { await load() }
    }

    private struct Outdated: Error {}

    private func answer(_ request: SessionRequest) async throws -> AIConsentAnswer {
        let response = try await client.send(request)
        if response.status == 200 { return try JSONDecoder().decode(AIConsentAnswer.self, from: response.body) }
        if ServerProblem(body: response.body).code == ConsentCode.textOutdated { throw Outdated() }
        throw RequestFailure(response)
    }

    private func show(_ answer: AIConsentAnswer) {
        failure = nil
        if answer.accepted {
            status = .accepted
        } else if answer.textVersion > Self.textVersion {
            status = .updateRequired
        } else {
            status = .notAccepted(version: answer.textVersion)
        }
    }
}
