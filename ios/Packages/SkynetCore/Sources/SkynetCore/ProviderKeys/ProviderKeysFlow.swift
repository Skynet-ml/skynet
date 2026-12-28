import Foundation

public struct ProviderKeysState: Equatable, Sendable {
    /// Nil until the first answer.
    public internal(set) var keys: [ProviderKey]?
    /// Why the last load failed. The keys of an earlier load stay.
    public internal(set) var loadFailure: RequestFailure?
    public internal(set) var notice: ProviderKeyNotice?
    /// Why the last add was refused. The page with the form shows it.
    public internal(set) var addFailure: ProviderKeyFailure?
    public internal(set) var isAdding = false
    /// The keys with an open test or deletion.
    public internal(set) var busy: Set<String> = []

    public init() {}
}

/// Lists, adds, tests and deletes the provider keys of the account.
///
/// Two actions can be open at the same time. Each answer has a number, so a late one never hides a newer one.
@MainActor
public final class ProviderKeysFlow {
    public private(set) var state = ProviderKeysState() {
        didSet { if state != oldValue { onChange(state) } }
    }
    public var onChange: @MainActor (ProviderKeysState) -> Void = { _ in }

    private let client: SignedInClient
    private var clock = 0
    /// The number of the load on the screen.
    private var shownLoad = 0
    /// When an add, a test or a deletion last changed the list.
    private var lastChange = 0
    /// The number of the action whose notice came last.
    private var shownNotice = 0

    public init(client: SignedInClient) {
        self.client = client
    }

    public func load() async {
        while true {
            let number = tick()
            var keys: [ProviderKey]?
            var failure: RequestFailure?
            do {
                let response = try await client.send(.providerKeys)
                guard response.status == 200 else { throw RequestFailure(response) }
                keys = try JSONDecoder().decode(ProviderKeyList.self, from: response.body).keys
            } catch {
                // A page that closes cancels its load. That is not a failure.
                if Task.isCancelled { return }
                failure = RequestFailure(thrown: error)
            }
            guard number > shownLoad else { return }
            // The server can have made this list before the change, so ask again.
            if keys != nil, number < lastChange { continue }
            shownLoad = number
            var new = state
            if let keys { new.keys = keys }
            new.loadFailure = failure
            state = new
            return
        }
    }

    /// Call it when the page with the form opens.
    public func beginAdd() {
        state.addFailure = nil
    }

    /// Sends the key one time. Without an answer it loads the list, and the person decides about another try.
    ///
    /// - Returns: True when the page with the form can close. False when it shows `addFailure`.
    public func add(_ form: ProviderKeyForm) async -> Bool {
        guard !state.isAdding, form.isComplete else { return false }
        let number = begin()
        state.addFailure = nil
        state.isAdding = true
        defer { state.isAdding = false }
        let known = state.keys.map { Set($0.map(\.id)) }

        var response: SessionResponse?
        do {
            response = try await client.send(.addProviderKey(form))
        } catch {
            let failure = RequestFailure(thrown: error)
            // Every other error comes before the send, for example a session that ended.
            guard failure == .offline else {
                state.addFailure = .request(failure)
                return false
            }
        }
        if let response {
            if response.status == 201, let key = try? JSONDecoder().decode(ProviderKey.self, from: response.body) {
                change { keys in
                    if !keys.contains(where: { $0.id == key.id }) { keys.append(key) }
                }
                show(.added, number)
                if state.keys == nil { await load() }
                return true
            }
            guard Self.isUnclear(response) else {
                state.addFailure = ProviderKeyFailure(response)
                return false
            }
        }
        await load()
        let isNew = known.map { known in
            (state.keys ?? []).contains {
                !known.contains($0.id) && $0.provider == form.provider?.id && $0.last4 == form.secret.last4
            }
        }
        show(isNew == true ? .added : .addIsUnknown, number)
        return true
    }

    public func test(_ id: String) async {
        await act(on: id, .testProviderKey(id)) { response, number in
            guard response.status == 200,
                let key = try? JSONDecoder().decode(ProviderKey.self, from: response.body)
            else { return self.refuse(ProviderKeyFailure(response), id, number) }
            self.change { keys in
                if let index = keys.firstIndex(where: { $0.id == id }) { keys[index] = key }
            }
            self.show(Self.notice(ofTested: key), number)
        }
    }

    public func delete(_ id: String) async {
        await act(on: id, .deleteProviderKey(id)) { response, number in
            guard response.status == 200 else { return self.refuse(ProviderKeyFailure(response), id, number) }
            self.change { $0.removeAll { $0.id == id } }
        }
    }

    public func closeNotice() {
        state.notice = nil
    }

    /// The answer is no refusal: a proxy or a crash gave it, or the app cannot read it. The server can have done
    /// the work.
    private static func isUnclear(_ response: SessionResponse) -> Bool {
        !(400..<500).contains(response.status) && ServerProblem(body: response.body).code == nil
    }

    private static func notice(ofTested key: ProviderKey) -> ProviderKeyNotice {
        switch key.status {
        case "verified": .works
        case ProviderKey.failedStatus: .failed(.rejected)
        default: .failed(.notChecked)
        }
    }

    private func act(
        on id: String, _ request: SessionRequest, answered: (SessionResponse, Int) -> Void
    ) async {
        guard !state.busy.contains(id) else { return }
        let number = begin()
        state.busy.insert(id)
        defer { state.busy.remove(id) }
        do {
            let response = try await client.send(request)
            if response.status != 200, Self.isUnclear(response) { throw RequestFailure(response) }
            answered(response, number)
        } catch {
            // The server can have done the work, so the list decides what is true now.
            await load()
            let isGone = state.loadFailure == nil && state.keys?.contains { $0.id == id } == false
            if !isGone { show(.failed(.request(RequestFailure(thrown: error))), number) }
        }
    }

    private func refuse(_ failure: ProviderKeyFailure, _ id: String, _ number: Int) {
        change { keys in
            switch failure {
            case .alreadyDeleted: keys.removeAll { $0.id == id }
            case .unreadable:
                if let index = keys.firstIndex(where: { $0.id == id }) {
                    keys[index].status = ProviderKey.failedStatus
                }
            default: break
            }
        }
        show(.failed(failure), number)
    }

    private func change(_ edit: (inout [ProviderKey]) -> Void) {
        lastChange = tick()
        guard var keys = state.keys else { return }
        edit(&keys)
        state.keys = keys
    }

    private func begin() -> Int {
        state.notice = nil
        return tick()
    }

    private func show(_ notice: ProviderKeyNotice, _ number: Int) {
        guard number > shownNotice else { return }
        shownNotice = number
        state.notice = notice
    }

    private func tick() -> Int {
        clock += 1
        return clock
    }
}
