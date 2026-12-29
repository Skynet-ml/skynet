import Foundation
import SkynetCore

/// Keeps the last choices in the user defaults. It writes no text, name, path or branch.
@MainActor
final class ComputerNewChatDefaults: ComputerNewChatMemory {
    private struct Entry: Codable {
        let model: String?
        let account: String?
        let effort: String?
        let isFast: Bool
        let isPlanning: Bool
        let mode: String?
    }

    static let storageKey = "computer_new_chat.last"
    private let defaults: UserDefaults

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
    }

    func settings(computerID: String, key: String) -> ComputerNewChatSettings? {
        entries[computerID]?[key].map {
            ComputerNewChatSettings(
                model: $0.model, accountID: $0.account, effort: $0.effort, isFast: $0.isFast,
                isPlanning: $0.isPlanning, mode: $0.mode.flatMap(ComputerChatMode.init(name:)))
        }
    }

    func save(_ settings: ComputerNewChatSettings, computerID: String, key: String) {
        entries[computerID, default: [:]][key] = Entry(
            model: settings.model, account: settings.accountID, effort: settings.effort, isFast: settings.isFast,
            isPlanning: settings.isPlanning, mode: settings.mode?.rawValue)
    }

    func delete(computerID: String) { entries[computerID] = nil }

    func deleteAll() { defaults.removeObject(forKey: Self.storageKey) }

    /// Damaged data counts as no choices.
    private var entries: [String: [String: Entry]] {
        get {
            defaults.data(forKey: Self.storageKey)
                .flatMap { try? JSONDecoder().decode([String: [String: Entry]].self, from: $0) } ?? [:]
        }
        set { defaults.set(try? JSONEncoder().encode(newValue), forKey: Self.storageKey) }
    }
}
