import Combine
import Foundation
import Observation
import SkynetCore
import UIKit

/// The terminals of this phone on one computer. A chat and the row of a computer can both show it.
@MainActor
@Observable
final class ComputerTerminals {
    /// The computer allows two terminals at a time.
    static let limit = 2

    let computerName: String
    /// The panel and its entry show only when this is true.
    private(set) var isAllowed = false
    /// The folders that the person approved for the phone.
    private(set) var folders: [ComputerPolicy.Folder] = []
    /// `nil` until the first list is here. A failed load keeps the last one.
    private(set) var running: [ComputerTerminalInfo]?
    private(set) var problem: ComputerTerminalProblem?
    /// The terminal on the screen.
    private(set) var current: ComputerTerminal?

    @ObservationIgnored private let commands: any ComputerTerminalCommanding
    @ObservationIgnored private let confirming: any ComputerTerminalConfirming
    @ObservationIgnored private let makeScreen: () -> any ComputerTerminalScreen
    @ObservationIgnored private let now: () -> ContinuousClock.Instant
    /// The terminals that the person left and that still run.
    @ObservationIgnored private var left: [String: ComputerTerminal] = [:]
    /// The number of the last load. An older answer does not count.
    @ObservationIgnored private var loads = 0
    @ObservationIgnored private var locks: AnyCancellable?

    init(
        computerName: String, commands: any ComputerTerminalCommanding, confirming: any ComputerTerminalConfirming,
        now: @escaping () -> ContinuousClock.Instant = { .now }, notifications: NotificationCenter = .default,
        makeScreen: @escaping () -> any ComputerTerminalScreen
    ) {
        self.computerName = computerName
        self.commands = commands
        self.confirming = confirming
        self.now = now
        self.makeScreen = makeScreen
        // The same signals as the key of this phone in the Secure Enclave. The lock notice can come after iOS
        // suspends the app, so the move to the background also locks. Face ID does not move the app there.
        locks = notifications.publisher(for: UIApplication.didEnterBackgroundNotification)
            .merge(with: notifications.publisher(for: UIApplication.protectedDataWillBecomeUnavailableNotification))
            .sink { [weak self] _ in
                guard let self, current != nil else { return }
                phoneLocked()
            }
    }

    /// Call it at the start and when the computer sends new limits. No policy means that the
    /// computer did not send one. The folder of the chat comes first in the choice.
    func limitsChanged(_ policy: ComputerPolicy?, firstFolderID: String? = nil) {
        isAllowed = policy.map { $0.supportedGroups.contains(.terminal) && $0.allowedGroups.contains(.terminal) } ?? false
        let approved = isAllowed ? policy?.folders ?? [] : []
        folders = approved.filter { $0.id == firstFolderID } + approved.filter { $0.id != firstFolderID }
        guard !isAllowed else { return }
        loads += 1
        running = nil
        problem = nil
        left = [:]
        current?.notAllowed()
    }

    func load() async {
        guard isAllowed else { return }
        loads += 1
        let load = loads
        do {
            try await confirming.confirm(.list)
            guard load == loads else { return }
            let list = try await commands.list()
            guard load == loads else { return }
            running = list
            left = left.filter { id, _ in list.contains { $0.id == id } }
            problem = nil
        } catch {
            // A screen that closes cancels its load. That says nothing about the computer.
            guard load == loads, !Task.isCancelled else { return }
            let problem = ComputerTerminalProblem(error)
            if problem == .notAllowed { limitsChanged(nil) } else { self.problem = problem }
        }
    }

    /// Why the panel shows only "locked". A list that is there stays.
    var lockReason: UnlockFailure? {
        guard running == nil else { return nil }
        return problem == .noPasscode ? .noPasscode : problem == .notConfirmed ? .cancelled : nil
    }

    var canStart: Bool { isAllowed && current == nil && (running?.count ?? 0) < Self.limit }

    func start(in folder: ComputerPolicy.Folder) async {
        if canStart { await open(.folder(folder)) }
    }

    func resume(_ terminal: ComputerTerminalInfo) async {
        if isAllowed, current == nil { await open(.running(terminal)) }
    }

    private func open(_ target: ComputerTerminal.Target) async {
        let terminal: ComputerTerminal
        if case .running(let info) = target, let old = left.removeValue(forKey: info.id), old.canComeBack {
            old.comeBack(screen: makeScreen())
            terminal = old
        } else {
            terminal = ComputerTerminal(
                target: target, screen: makeScreen(), commands: commands, confirming: confirming, now: now)
        }
        current = terminal
        await terminal.open()
        // The person left while the computer started it, so the list does not have it yet.
        if current !== terminal { await load() }
    }

    /// Ends the terminal on the screen. It stays on the screen when the computer did not end it.
    func endCurrent() async {
        guard let terminal = current else { return }
        await terminal.end()
        if terminal.isEnded { await close(terminal) }
    }

    /// Leaves the terminal on the screen. It runs on the computer until 30 minutes pass with no input.
    func leaveCurrent() async {
        guard let terminal = current else { return }
        terminal.keepRunning()
        if let info = terminal.info, !terminal.isEnded { left[info.id] = terminal }
        await close(terminal)
    }

    private func close(_ terminal: ComputerTerminal) async {
        guard current === terminal else { return }
        current = nil
        await load()
    }

    /// The phone locked, or the app went to the background.
    func phoneLocked() {
        loads += 1
        current?.phoneLocked()
    }
}
