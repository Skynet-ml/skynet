import Foundation
import Observation
import SkynetCore

/// The terminal commands of one computer, with its present limits, connection and command key.
@MainActor
final class ComputerTerminalLink: ComputerTerminalCommanding, ComputerTerminalConfirming {
    typealias Events = AsyncThrowingStream<ComputerTerminalEvent, any Error>

    private let computerID: String
    private let relay: any ComputerRelay
    private let unlock: ComputerUnlock
    private let policy: @MainActor () -> ComputerPolicy?
    private let connection: @MainActor () -> RelayState

    /// The end of the output that the phone has. The positions of another shell have no meaning for it.
    private struct Place {
        let shellID: String
        var position: Int
    }
    private var places: [String: Place] = [:]
    /// The output in the answer of `open`. The next `events` shows it.
    private var opened: [String: (output: ComputerTerminalWire.Output, isNew: Bool)] = [:]
    /// The present reader of each terminal.
    private var readers: [String: (token: UUID, isConnected: Bool)] = [:]

    init(
        computerID: String, relay: any ComputerRelay, unlock: ComputerUnlock,
        policy: @escaping @MainActor () -> ComputerPolicy?, connection: @escaping @MainActor () -> RelayState
    ) {
        self.computerID = computerID
        self.relay = relay
        self.unlock = unlock
        self.policy = policy
        self.connection = connection
    }

    /// Does not ask when the command cannot go out.
    func confirm(_ use: ComputerTerminalUse) async throws {
        try check()
        if use == .open {
            try await unlock.askAgain(computerID)
        } else {
            try await unlock.unlock(computerID)
        }
        // The limits can change while the person looks at the question of Face ID.
        try check()
    }

    // MARK: - Commands

    /// A terminal that ended is not in the list, because nobody can open it.
    func list() async throws -> [ComputerTerminalInfo] {
        let list: ComputerTerminalWire.List = try await ask(.terminalList, .init())
        return list.terminals.filter { $0.ended == nil }.map { .init(id: $0.id, folderName: $0.folderName) }
    }

    func start(in folderID: String, size: ComputerTerminalSize) async throws -> ComputerTerminalInfo {
        let size = Self.allowed(size)
        let output: ComputerTerminalWire.Output = try await ask(
            .terminalOpen, .init(folderID: folderID, columns: size.columns, rows: size.rows))
        keep(output, isNew: true)
        let folder = policy()?.folders.first { $0.id == folderID }
        return ComputerTerminalInfo(id: output.terminalID, folderName: folder?.name ?? "")
    }

    /// A reader that is there gets the output of the answer from the relay client.
    func open(_ id: String, size: ComputerTerminalSize) async throws {
        let size = Self.allowed(size)
        let output: ComputerTerminalWire.Output = try await ask(
            .terminalOpen,
            .init(
                terminalID: id, columns: size.columns, rows: size.rows,
                position: readers[id] == nil ? nil : places[id]?.position))
        if readers[id] == nil { keep(output, isNew: false) }
    }

    private func keep(_ output: ComputerTerminalWire.Output, isNew: Bool) {
        opened[output.terminalID] = (output, isNew)
        places[output.terminalID] = Place(shellID: output.shellID, position: output.position)
    }

    /// The computer refuses the input when another shell runs now.
    func send(_ input: [UInt8], to id: String) async throws {
        guard let place = places[id] else { throw ComputerTerminalError.notSent }
        guard let text = String(validating: input, as: UTF8.self) else { throw ComputerTerminalError.refused(.other) }
        _ = try await send(.terminalInput, .init(terminalID: id, shellID: place.shellID, data: text))
    }

    func resize(_ id: String, to size: ComputerTerminalSize) async throws {
        let size = Self.allowed(size)
        _ = try await send(.terminalResize, .init(terminalID: id, columns: size.columns, rows: size.rows))
    }

    func end(_ id: String) async throws { _ = try await send(.terminalEnd, .init(terminalID: id)) }

    /// The sizes that the computer takes.
    private static func allowed(_ size: ComputerTerminalSize) -> ComputerTerminalSize {
        .init(columns: min(max(size.columns, 2), 500), rows: min(max(size.rows, 2), 300))
    }

    private func send(_ type: RemoteCommandType, _ body: ComputerTerminalWire.Command) async throws -> Data {
        do {
            return try await relay.send(try RemoteCommand(type, body: body), timeout: .seconds(60))
        } catch {
            throw ComputerTerminalWire.error(error)
        }
    }

    private func ask<Answer: Decodable>(
        _ type: RemoteCommandType, _ body: ComputerTerminalWire.Command
    ) async throws -> Answer {
        try JSONDecoder().decode(Answer.self, from: try await send(type, body))
    }

    // MARK: - Output

    func events(of id: String, after position: Int?) async -> Events {
        let first = opened.removeValue(forKey: id)
        if let first, first.isNew, first.output.start == 0 {
            places[id] = Place(shellID: first.output.shellID, position: 0)
        } else if let position, first == nil {
            places[id]?.position = position
        } else {
            places[id] = nil
        }
        let (stream, events) = Events.makeStream()
        let token = UUID()
        readers[id] = (token, true)
        let reader = Task {
            do {
                if let first {
                    // The screen starts empty, and the program gets the answers to its first questions.
                    if first.isNew, first.output.start == 0 {
                        events.yield(.reload(.init(start: 0, end: 0, bytes: [])))
                    }
                    _ = try take(first.output, events)
                }
                while try await !read(id, events), !Task.isCancelled {}
                events.finish()
            } catch {
                events.finish(throwing: ComputerTerminalWire.error(error))
            }
            if readers[id]?.token == token { readers[id] = nil }
        }
        events.onTermination = { _ in reader.cancel() }
        watchConnection(of: id, token, events)
        return stream
    }

    /// Follows the terminal. The relay client follows it again after each new connection.
    ///
    /// - Returns: False when the phone must follow from the start, because another shell runs now.
    private func read(_ id: String, _ events: Events.Continuation) async throws -> Bool {
        let start = places[id]?.position ?? 0
        let updates = await relay.follow(PairedRelaySession.terminalTopic(id)) { last in
            // The id of an output is "shell:position".
            let position = last?.split(separator: ":").last.flatMap { Int($0) }
            return try RemoteCommand(
                .terminalFollow, body: ComputerTerminalWire.Command(terminalID: id, position: position ?? start))
        }
        for try await update in updates {
            let body =
                switch update {
                case .snapshot(let body, _): body
                case .event(_, let body): body
                }
            switch try ComputerTerminalWire.update(body) {
            case .output(let output): if try !take(output, events) { return false }
            case .ended(let reason): events.yield(.ended(reason))
            }
        }
        return true
    }

    /// Shows what the phone does not have.
    ///
    /// - Returns: False when the output does not have the start of another shell.
    private func take(_ output: ComputerTerminalWire.Output, _ events: Events.Continuation) throws -> Bool {
        let (id, start, end) = (output.terminalID, output.start, output.position)
        guard start >= 0, output.skipped >= 0 else { throw RelayFailure.badEvent }
        let bytes = Array(((output.modes ?? "") + output.data).utf8)
        guard let place = places[id], place.shellID == output.shellID else {
            // The computer counted the gap from the position that the phone asked for.
            if places[id] != nil, start > output.skipped {
                places[id] = nil
                return false
            }
            places[id] = Place(shellID: output.shellID, position: end)
            events.yield(.reload(.init(start: start, end: end, bytes: bytes)))
            return true
        }
        guard end > place.position else { return true }
        places[id]?.position = end
        if start > place.position {
            events.yield(.skipped(to: start))
            events.yield(.output(.init(start: start, end: end, bytes: bytes)))
        } else {
            var new = String.UnicodeScalarView()
            new.append(contentsOf: output.data.unicodeScalars.dropFirst(place.position - start))
            events.yield(.output(.init(start: place.position, end: end, bytes: Array(String(new).utf8))))
        }
        return true
    }

    private func watchConnection(of id: String, _ token: UUID, _ events: Events.Continuation) {
        guard let reader = readers[id], reader.token == token else { return }
        let isConnected = withObservationTracking {
            connection() == .connected
        } onChange: {
            Task { @MainActor [weak self] in self?.watchConnection(of: id, token, events) }
        }
        guard isConnected != reader.isConnected else { return }
        readers[id]?.isConnected = isConnected
        events.yield(isConnected ? .connected : .reconnecting)
    }

    private func check() throws {
        guard policy()?.allows(.terminal) == true else { throw ComputerTerminalError.refused(.notAllowed) }
        guard connection() == .connected else { throw ComputerTerminalError.notSent }
    }
}

extension ComputerPolicy {
    fileprivate func allows(_ group: ComputerCommandGroup) -> Bool {
        supportedGroups.contains(group) && allowedGroups.contains(group)
    }
}

extension ComputerTerminals {
    /// The terminals of a computer with the real link and the view of the library. A chat and the
    /// row of a computer both use it.
    convenience init(
        computer: SavedComputer, relay: any ComputerRelay, unlock: ComputerUnlock,
        policy: @escaping @MainActor () -> ComputerPolicy?, connection: @escaping @MainActor () -> RelayState
    ) {
        let link = ComputerTerminalLink(
            computerID: computer.id, relay: relay, unlock: unlock, policy: policy, connection: connection)
        self.init(computerName: computer.name, commands: link, confirming: link) {
            #if canImport(SwiftTerm) && canImport(UIKit)
            ComputerTerminalLibraryScreen()
            #else
            ComputerTerminalNoScreen()
            #endif
        }
    }
}

#if !(canImport(SwiftTerm) && canImport(UIKit))
/// The logic also builds on Linux, where the library has no view.
private final class ComputerTerminalNoScreen: ComputerTerminalScreen {
    weak var terminal: ComputerTerminal?
    let usesApplicationCursor = false
    let usesBracketedPaste = false
    func reset() {}
    func show(_ bytes: [UInt8]) {}
}
#endif
