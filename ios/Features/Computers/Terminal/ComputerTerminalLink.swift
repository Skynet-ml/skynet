import SkynetCore

/// The terminal commands of one computer, with its present limits, connection and command key.
@MainActor
struct ComputerTerminalLink: ComputerTerminalCommanding, ComputerTerminalConfirming {
    let computerID: String
    let unlock: ComputerUnlock
    let policy: @MainActor () -> ComputerPolicy?
    let connection: @MainActor () -> RelayState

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

    // SKY-1733: send the `terminal` commands. Each function then replaces `notSent` with its command and its answer.

    func list() async throws -> [ComputerTerminalInfo] { throw notSent() }

    func start(in folderID: String, size: ComputerTerminalSize) async throws -> ComputerTerminalInfo { throw notSent() }

    func open(_ id: String, size: ComputerTerminalSize) async throws { throw notSent() }

    func send(_ input: [UInt8], to id: String) async throws { throw notSent() }

    func resize(_ id: String, to size: ComputerTerminalSize) async throws { throw notSent() }

    func end(_ id: String) async throws { throw notSent() }

    func events(of id: String, after position: Int?) async -> AsyncThrowingStream<ComputerTerminalEvent, any Error> {
        AsyncThrowingStream { $0.finish(throwing: notSent()) }
    }

    private func notSent() -> any Error { ComputerTerminalError.notSent }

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
        computer: PairedComputer, unlock: ComputerUnlock, policy: @escaping @MainActor () -> ComputerPolicy?,
        connection: @escaping @MainActor () -> RelayState
    ) {
        let link = ComputerTerminalLink(computerID: computer.id, unlock: unlock, policy: policy, connection: connection)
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
