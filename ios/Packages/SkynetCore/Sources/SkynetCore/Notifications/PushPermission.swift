/// Decides when the app may ask for notifications. App start is not a moment.
public actor PushPermission {
    public enum Moment: Sendable {
        case chatTurnStarted, activeRunOpened
    }

    /// What the Account tab shows.
    public enum State: Sendable {
        case on
        /// Only iOS Settings can change it.
        case openSettings
        /// iOS never asked, so a button in Account can show the system prompt.
        case canTurnOn
    }

    private let system: any NotificationSystem
    private let store: any NotificationStore
    private let registrar: DeviceRegistrar
    private var explaining = false

    public init(system: any NotificationSystem, store: any NotificationStore, registrar: DeviceRegistrar) {
        self.system = system
        self.store = store
        self.registrar = registrar
    }

    /// Whether to show the short sentence now. After true, call `answer` or `dismissed`.
    public func shouldExplain(at moment: Moment) async -> Bool {
        guard await system.authorization() == .notDetermined, !store.declined, !explaining else { return false }
        explaining = true
        return true
    }

    /// The person answered the sentence. A no here is a refusal: the app does not ask again.
    public func answer(accepted: Bool) async {
        explaining = false
        if accepted {
            await turnOn()
        } else {
            store.declined = true
        }
    }

    /// The sentence went away without an answer, so a later moment can show it.
    public func dismissed() {
        explaining = false
    }

    public func state() async -> State {
        switch await system.authorization() {
        case .allowed: .on
        case .denied: .openSettings
        case .notDetermined: .canTurnOn
        }
    }

    /// Shows the system prompt because the person asked for notifications.
    public func turnOn() async {
        guard await system.authorization() == .notDetermined else { return }
        if await !system.requestAuthorization() {
            store.declined = true
        }
        await registrar.refresh()
    }
}
