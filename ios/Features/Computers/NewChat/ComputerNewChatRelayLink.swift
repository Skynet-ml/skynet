import Foundation
import SkynetCore

/// The commands of the starts on their way. They stay when the connection to a computer is a new one,
/// so that the phone can still ask what became of a start. They hold no text.
@MainActor
final class ComputerNewChatStarts {
    struct Command {
        let id: String
        let madeAt: ContinuousClock.Instant
    }

    /// Every command of an id, the oldest first. A second start with the same id says nothing about the first.
    fileprivate(set) var commands: [String: [Command]] = [:]

    /// Nobody can ask about this start any more.
    func forget(_ clientTurnID: String) { commands[clientTurnID] = nil }
}

/// What the "New chat" sheet needs of the connection. `RoutedRelay` is the real one.
protocol ComputerNewChatRelay: ComputerRelay {
    /// Tries every way again at once.
    func enterForeground() async
    func states() async -> AsyncStream<RelayState>
    func limitUpdates() async -> AsyncStream<RemoteLimits>
}

extension RoutedRelay: ComputerNewChatRelay {}

/// The `new_chat` commands over the connection of the computer.
@MainActor
final class ComputerNewChatRelayLink: ComputerNewChatLink {
    /// The phone asks again after `pause`, and gives up after `patience`. `notKnown` is final only
    /// `lifetime` after the phone made the command. A clone can take minutes.
    struct Times {
        var pause = Duration.seconds(3)
        var lifetime = Duration.seconds(65)
        var patience = Duration.seconds(180)
    }

    private struct Body: Encodable {
        struct Repository: Encodable {
            let repository_id, branch: String
        }

        let client_turn_id, text, model, permission_mode, language, time_zone: String
        let fast, plan_mode: Bool
        let effort, account_id, folder_id: String?
        let repository: Repository?
    }

    private struct Started: Decodable {
        let chat_id: String
    }

    /// The most reads in a row by itself while the computer misses models. Then the person can ask again.
    private static let maxLoads = 10

    private let client: any ComputerNewChatRelay
    private let starts: ComputerNewChatStarts
    private let times: Times
    private let (changes, change) = AsyncStream<Void>.makeStream(bufferingPolicy: .bufferingNewest(1))
    private var loads = 0
    private var nextLoad: Task<Void, Never>?

    init(client: any ComputerNewChatRelay, starts: ComputerNewChatStarts, times: Times = Times()) {
        self.client = client
        self.starts = starts
        self.times = times
    }

    func events() async -> AsyncStream<ComputerNewChatEvent> {
        let states = await client.states()
        let limits = await client.limitUpdates()
        return AsyncStream { [changes] continuation in
            let others = [
                Task { for await _ in limits { continuation.yield(.reportChanged) } },
                Task { for await _ in changes { continuation.yield(.reportChanged) } },
            ]
            let task = Task {
                for await state in states { continuation.yield(.state(state)) }
                continuation.finish()
            }
            continuation.onTermination = { _ in
                for task in others + [task] { task.cancel() }
            }
        }
    }

    func retry() async { await client.enterForeground() }

    func report() async throws -> ComputerNewChatReport {
        let answer = try await client.send(RemoteCommand(.newChatCapabilities), timeout: .seconds(60))
        guard let wire = try? JSONDecoder().decode(ComputerNewChatWire.self, from: answer) else {
            throw RelayFailure.badEvent
        }
        nextLoad?.cancel()
        // Also "unknown" ends when the computer lists its models.
        if wire.models_state != "ready", loads < Self.maxLoads {
            loads += 1
            nextLoad = Task { [change, times] in
                guard (try? await Task.sleep(for: times.pause)) != nil else { return }
                change.yield()
            }
        } else {
            loads = 0
        }
        return wire.report
    }

    func start(_ request: ComputerNewChatRequest) async throws -> String {
        let command: RemoteCommand
        do { command = try RemoteCommand(.newChatStart, body: Self.body(request)) } catch {
            // Nothing left the phone.
            throw RelayFailure(error)
        }
        starts.commands[request.clientTurnID, default: []].append(.init(id: command.id, madeAt: .now))
        let answer: Data
        do {
            answer = try await client.send(command, timeout: .seconds(60))
        } catch RelayFailure.refused(let code, let reason) where Self.isUnsure(code: code, reason: reason) {
            throw RelayFailure.answerLost
        }
        // The computer said yes, so the chat can exist.
        guard let started = try? JSONDecoder().decode(Started.self, from: answer) else { throw RelayFailure.answerLost }
        return started.chat_id
    }

    func result(of clientTurnID: String) async throws -> ComputerNewChatResult {
        let end = ContinuousClock.now + times.patience
        var results: [ComputerNewChatResult] = []
        for command in starts.commands[clientTurnID] ?? [] {
            let result = try await result(of: command, until: end)
            if case .started = result { return result }
            results.append(result)
        }
        // One command that can have made the chat is enough to be not sure.
        return results.contains(.unknown) ? .unknown : results.last ?? .unknown
    }

    private func result(
        of command: ComputerNewChatStarts.Command, until end: ContinuousClock.Instant
    ) async throws -> ComputerNewChatResult {
        while true {
            let wasFinal = ContinuousClock.now >= command.madeAt + times.lifetime
            let answer = try await client.send(
                RemoteCommand(.commandStatus, body: ["command_id": command.id]), timeout: .seconds(10))
            let status = try JSONDecoder().decode(RemoteCommandStatus.self, from: answer)
            switch status.state {
            case .running: break
            case .notKnown:
                if wasFinal { return .notStarted }
            case .done, .refused:
                if status.code == "ok" { return status.ids?["chat_id"].map { .started(chatID: $0) } ?? .unknown }
                let code = status.code ?? ""
                let reason = status.reason ?? ""
                if Self.isUnsure(code: code, reason: reason) { return .unknown }
                return .refused(code: reason.isEmpty ? code : reason)
            }
            guard ContinuousClock.now < end else { return .unknown }
            try await Task.sleep(for: times.pause)
        }
    }

    /// The computer stopped in the middle of the work, so the chat can exist.
    private static func isUnsure(code: String, reason: String) -> Bool {
        code == "result_unknown" || code == "failed" && ["cancelled", "error"].contains(reason)
    }

    private static func body(_ request: ComputerNewChatRequest) -> Body {
        var folder: String?
        var repository: Body.Repository?
        switch request.target {
        case .folder(let id): folder = id
        case .repository(let id, let branch): repository = .init(repository_id: id, branch: branch)
        }
        return Body(
            client_turn_id: request.clientTurnID, text: request.text, model: request.model,
            permission_mode: request.mode.rawValue, language: request.language, time_zone: request.timeZone,
            fast: request.isFast, plan_mode: request.isPlanning, effort: request.effort,
            account_id: request.accountID, folder_id: folder, repository: repository)
    }
}

/// `CAPABILITIES` of `protocol.schema.json`, as far as the sheet needs it.
struct ComputerNewChatWire: Decodable {
    struct CLI: Decodable {
        let cli_id, name, signed_in: String
        let installed, enabled: Bool
    }

    struct Model: Decodable {
        let model, label, paid_by: String
        let efforts, permission_modes: [String]
        let fast, plan_mode: Bool
        let cli_id, key_id: String?
    }

    struct Account: Decodable {
        let account_id, cli_id, name, quota: String
        let `default`, paused: Bool
        /// In milliseconds since 1970.
        let paused_until: Double?
    }

    struct Key: Decodable {
        let key_id, label, last4, state: String
    }

    struct Repository: Decodable {
        let repository_id, name: String
        let branches: [String]
        let default_branch: String?
    }

    let clis: [CLI]
    let models: [Model]
    let models_state: String
    let accounts: [Account]
    let saved_keys: [Key]
    let repositories: [Repository]
    let limits: RemoteLimits
    let default_model, default_permission_mode: String?

    var report: ComputerNewChatReport {
        ComputerNewChatReport(
            clis: clis.map {
                .init(
                    id: $0.cli_id, name: $0.name, isInstalled: $0.installed, isEnabled: $0.enabled,
                    isSignedIn: $0.signed_in == "yes" ? .yes : $0.signed_in == "no" ? .no : .unknown)
            },
            accounts: accounts.map {
                .init(
                    id: $0.account_id, cliID: $0.cli_id, name: $0.name, isDefault: $0.default, pause: Self.pause($0))
            },
            keys: saved_keys.map {
                .init(
                    id: $0.key_id, label: $0.label, lastCharacters: $0.last4,
                    works: $0.state == "ok" ? .yes : $0.state == "refused" ? .no : .unknown)
            },
            models: models.compactMap(Self.model),
            folders: limits.folders.map { .init(id: $0.id, name: $0.name) },
            repositories: repositories.map {
                .init(id: $0.repository_id, name: $0.name, branches: $0.branches, defaultBranch: $0.default_branch)
            },
            highestMode: ComputerChatMode(name: limits.highestMode) ?? .supervised,
            defaultMode: default_permission_mode.flatMap(ComputerChatMode.init(name:)) ?? .supervised,
            defaultModel: default_model, hasAllModels: models_state == "ready")
    }

    private static func pause(_ account: Account) -> ComputerNewChatReport.Pause? {
        if account.paused { return .byPerson }
        guard account.quota == "used_up" else { return nil }
        return .limitReached(until: account.paused_until.map { Date(timeIntervalSince1970: $0 / 1000) })
    }

    /// Nothing for a payer that this app does not know: the person must always see who pays.
    private static func model(_ row: Model) -> ComputerNewChatReport.Model? {
        let payer: ComputerNewChatReport.Payer
        switch row.paid_by {
        case "cli_plan": payer = .cli(row.cli_id ?? "")
        case "skynet_credit": payer = .credit
        // Without its key the sheet shows the model in gray.
        case "own_key": payer = .key(row.key_id ?? "")
        default: return nil
        }
        return .init(
            id: row.model, name: row.label, payer: payer, efforts: row.efforts, hasFastAnswers: row.fast,
            hasPlanMode: row.plan_mode, modes: row.permission_modes.compactMap(ComputerChatMode.init(name:)))
    }
}
