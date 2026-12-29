import CryptoKit
import Foundation
import Observation
import SkynetCore

/// A text that went to a computer and has no answer yet.
struct UnansweredCommand: Codable, Identifiable {
    var id: String { command.id }
    let account: String
    let computerID: String
    /// The hash of `SavedComputer.keys`. A new pairing with the same computer has another one.
    let pairing: Data
    let chatID: String
    /// The exact command. The computer runs its id one time.
    let command: RemoteCommand
    let text: String
    let mediaIDs: [String]
    let date: Date
    /// How often the person sent it again.
    var resends = 0

    var action: ComputerChatAction {
        let text = ComputerChatText(text, mediaIDs: mediaIDs)
        return switch command.type {
        case .chatsSteer: .steer(text, turnID: command.turnID)
        case .chatsQueue: .queue(text)
        default: .send(text)
        }
    }
}

/// Keeps the texts with no answer of one account, one file for each text. The files are private: iOS
/// encrypts them while the phone is locked, and they are in no backup.
@MainActor
@Observable
final class UnansweredCommands {
    static let maxResends = 2
    static let maxCount = 20
    /// The computer keeps the ids for 90 days. After that time a text could run two times.
    static let maxAge: TimeInterval = 30 * 24 * 60 * 60

    private var entries: [UnansweredCommand] = []
    /// The commands that wait for their answer now.
    private var onTheirWay: Set<String> = []
    /// The pairings with an open chat. Nothing is kept for another one, also after a removal or a sign-out.
    private var pairings: [String: Data] = [:]
    @ObservationIgnored private let account: String
    @ObservationIgnored private let folder: URL?
    @ObservationIgnored private let now: () -> Date

    /// - Parameter folder: Only this class uses it. Without it, the texts are only in memory.
    init(account: String = "", folder: URL? = nil, now: @escaping () -> Date = { .now }) {
        self.account = account
        self.folder = folder
        self.now = now
        load()
    }

    /// Reads the texts for a computer. The ones of an earlier pairing with it go away.
    func open(_ computer: SavedComputer) {
        load()
        let pairing = Self.hash(computer)
        pairings[computer.id] = pairing
        for entry in entries where entry.computerID == computer.id && entry.pairing != pairing { remove(entry.id) }
    }

    /// The texts of a chat that wait for the person, the oldest one first.
    func waiting(for computer: SavedComputer, chatID: String) -> [UnansweredCommand] {
        entries.filter {
            $0.computerID == computer.id && $0.pairing == pairings[computer.id] && $0.chatID == chatID
                && !onTheirWay.contains($0.id)
        }
    }

    /// Keeps a text before it goes. The second time for the same command counts as "send again".
    func begin(_ command: RemoteCommand, _ message: ComputerChatText, for computer: SavedComputer, chatID: String) {
        let pairing = Self.hash(computer)
        guard pairings[computer.id] == pairing else { return }
        onTheirWay.insert(command.id)
        var entry = UnansweredCommand(
            account: account, computerID: computer.id, pairing: pairing, chatID: chatID, command: command,
            text: message.text, mediaIDs: message.mediaIDs, date: now())
        if let index = entries.firstIndex(where: { $0.id == command.id }) {
            entries[index].resends += 1
            entry = entries[index]
        } else {
            entries.append(entry)
            if entries.count > Self.maxCount, let oldest = entries.first(where: { !onTheirWay.contains($0.id) }) {
                remove(oldest.id)
            }
        }
        write(entry)
    }

    /// The answer got lost, so the text waits for the person.
    func end(_ id: String) { onTheirWay.remove(id) }

    func remove(_ id: String) {
        entries.removeAll { $0.id == id }
        onTheirWay.remove(id)
        if let file = file(id) { try? FileManager.default.removeItem(at: file) }
    }

    func delete(_ computerID: String) {
        load()
        pairings[computerID] = nil
        for entry in entries where entry.computerID == computerID { remove(entry.id) }
    }

    func deleteAll() {
        pairings = [:]
        entries = []
        onTheirWay = []
        if let folder { try? FileManager.default.removeItem(at: folder) }
    }

    private static func hash(_ computer: SavedComputer) -> Data { Data(SHA256.hash(data: computer.keys)) }

    private func file(_ id: String) -> URL? { folder?.appending(path: id + ".json") }

    /// Deletes the files that are damaged, too old or of another account.
    private func load() {
        for entry in entries where !isFresh(entry) && !onTheirWay.contains(entry.id) { remove(entry.id) }
        let files = try? folder.map {
            try FileManager.default.contentsOfDirectory(at: $0, includingPropertiesForKeys: nil)
        }
        for file in files ?? [] {
            // A locked phone cannot read the file now.
            guard let data = try? Data(contentsOf: file) else { continue }
            guard let entry = try? JSONDecoder().decode(UnansweredCommand.self, from: data),
                entry.account == account, isFresh(entry), file.lastPathComponent == entry.id + ".json"
            else {
                try? FileManager.default.removeItem(at: file)
                continue
            }
            if !entries.contains(where: { $0.id == entry.id }) { entries.append(entry) }
        }
        entries.sort { $0.date < $1.date }
    }

    /// A date in the future comes from a wrong clock, so the age is not known.
    private func isFresh(_ entry: UnansweredCommand) -> Bool {
        abs(now().timeIntervalSince(entry.date)) < Self.maxAge
    }

    private func write(_ entry: UnansweredCommand) {
        guard var folder, let file = file(entry.id) else { return }
        do {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            var values = URLResourceValues()
            values.isExcludedFromBackup = true
            try folder.setResourceValues(values)
            try JSONEncoder().encode(entry).write(to: file, options: [.atomic, .completeFileProtection])
        } catch {
            // The text still goes and stays in memory. An old file has a wrong count of the resends.
            try? FileManager.default.removeItem(at: file)
        }
    }
}
