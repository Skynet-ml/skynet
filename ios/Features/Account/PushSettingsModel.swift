import Observation
import SkynetCore

/// The notification settings of one sign-in.
@MainActor @Observable final class PushSettingsModel {
    enum Status {
        case loading, ready, failed
    }

    private(set) var status = Status.loading
    private(set) var rows: [PushPreferences.Row] = []
    /// False when the server cannot send to an iPhone.
    private(set) var isAvailable = false
    /// Nil until iOS answers.
    private(set) var permission: PushPermission.State?
    private(set) var saveFailed = false
    @ObservationIgnored private let preferences: PushPreferences
    @ObservationIgnored private let pushPermission: PushPermission

    init(preferences: PushPreferences, permission: PushPermission) {
        self.preferences = preferences
        pushPermission = permission
    }

    /// The person asks again after a failure.
    func retry() async {
        status = .loading
        await load()
    }

    /// The view calls it when it appears. It shows no load after a failure, so it cannot start itself again.
    func load() async {
        await readPermission()
        do {
            try await preferences.load()
            rows = await preferences.rows
            isAvailable = await preferences.isAvailable
            status = .ready
        } catch {
            if status != .ready { status = .failed }
        }
    }

    /// Whether a push can come. iOS lets the app ask one time only, so it must not ask before that.
    func canSend() async -> Bool {
        if !isAvailable { await load() }
        return isAvailable
    }

    /// The person can change it in iOS Settings, so the view calls this each time that the app comes back.
    func readPermission() async {
        permission = await pushPermission.state()
    }

    func turnOn() async {
        await pushPermission.turnOn()
        await readPermission()
    }

    func set(_ row: PushPreferences.Row, isOn: Bool) async {
        saveFailed = false
        // At once, so that the switch does not jump back while the call starts.
        if let index = rows.firstIndex(where: { $0.eventType == row.eventType }) {
            rows[index] = PushPreferences.Row(eventType: row.eventType, isOn: isOn)
        }
        do {
            try await preferences.set(row.eventType, isOn: isOn)
        } catch {
            saveFailed = true
        }
        rows = await preferences.rows
    }

    func closeSaveError() {
        saveFailed = false
    }
}
