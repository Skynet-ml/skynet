import Foundation
import SkynetCore

/// The choices of the person about routes.
@MainActor
protocol ComputerRouteSettings: AnyObject {
    var isLocalNetworkExplained: Bool { get set }
    func isDirectOn(_ computerID: String) -> Bool
    func setDirectOn(_ isOn: Bool, _ computerID: String)
}

/// Keeps the routes and the choices on this phone. They hold no secret: the key hash of the
/// computer is public. The pairing store deletes them with the pairing.
@MainActor
final class ComputerRouteStore: ComputerRouteSettings {
    private static let explained = "computer-routes.local-network-explained"
    private static let off = "computer-routes.off"
    private static let records = "computer-routes.records"

    private let defaults: UserDefaults

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
    }

    var isLocalNetworkExplained: Bool {
        get { defaults.bool(forKey: Self.explained) }
        set { defaults.set(newValue, forKey: Self.explained) }
    }

    /// The direct route is on until the person turns it off.
    func isDirectOn(_ computerID: String) -> Bool { !turnedOff.contains(computerID) }

    func setDirectOn(_ isOn: Bool, _ computerID: String) {
        let others = turnedOff.filter { $0 != computerID }
        defaults.set(isOn ? others : others + [computerID], forKey: Self.off)
    }

    /// A record that cannot be read is no record. The server route brings a new one.
    func record(_ computerID: String) -> RouteRecord {
        allRecords[computerID].flatMap { try? JSONDecoder().decode(RouteRecord.self, from: $0) } ?? RouteRecord()
    }

    func save(_ record: RouteRecord, _ computerID: String) {
        guard let data = try? JSONEncoder().encode(record) else { return }
        defaults.set(allRecords.merging([computerID: data]) { $1 }, forKey: Self.records)
    }

    func delete(_ computerID: String) {
        defaults.set(allRecords.filter { $0.key != computerID }, forKey: Self.records)
        setDirectOn(true, computerID)
    }

    /// The sentence stays read, because the answer to iOS also stays.
    func deleteAll() {
        defaults.removeObject(forKey: Self.records)
        defaults.removeObject(forKey: Self.off)
    }

    private var turnedOff: [String] { defaults.stringArray(forKey: Self.off) ?? [] }
    private var allRecords: [String: Data] { defaults.dictionary(forKey: Self.records) as? [String: Data] ?? [:] }
}
