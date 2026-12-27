import Foundation

/// Who can edit a setup now.
public enum RunSetupLease: Sendable, Equatable {
    /// Not known: the first answer is open, or the connection is lost.
    case unknown
    case held
    case otherDevice
    case agent

    init(_ json: SetupJSON) throws(RunSetupFailure) {
        guard let held = json["held"].bool else { throw .unreadable }
        self = held ? .held : json["agent"].bool == true ? .agent : .otherDevice
    }
}

/// The stored web setup, as `GET /wizard/setup-draft` gives it.
struct RunSetupDraftSlot {
    let revision: Int
    let changed: Bool
    let draft: [String: Any]?

    init(_ json: SetupJSON) throws(RunSetupFailure) {
        guard let revision = json["revision"].int else { throw .unreadable }
        self.revision = revision
        changed = json["changed"].bool ?? false
        draft = json["draft"].object
    }
}

/// A change that the person makes on the review. The submit route takes no engine and no model, so
/// the change goes into the stored setup, and the server reviews it again.
enum RunSetupDraftEdit: Sendable, Equatable {
    case engine(String)
    case model(name: String, payment: RunSetupPayment)

    private static let sessionKey = "skynet.wizard.session.v1"

    /// Changes only its own fields. The rest of the web wizard's state stays as it is.
    func apply(to draft: [String: Any]) throws(RunSetupFailure) -> [String: Any] {
        guard var values = draft["values"] as? [String: Any],
            let text = values[Self.sessionKey] as? String,
            var session = try SetupJSON(data: Data(text.utf8)).object,
            var state = session["state"] as? [String: Any],
            var optimizer = state["optimizer"] as? [String: Any]
        else { throw .unreadable }
        switch self {
        case .engine(let id):
            optimizer["choice"] = id
        case .model(let name, let payment):
            // Limits and effort of the old model can be wrong for the new one, so they do not stay.
            var model: [String: Any] = ["name": name]
            model.merge(payment.fields) { $1 }
            optimizer["reflectionModel"] = model
            var follows = optimizer["followsDefaults"] as? [String: Any] ?? [:]
            follows["reflectionModel"] = false
            optimizer["followsDefaults"] = follows
        }
        state["optimizer"] = optimizer
        session["state"] = state
        guard let data = try? JSONSerialization.data(withJSONObject: session) else { throw .unreadable }
        values[Self.sessionKey] = String(decoding: data, as: UTF8.self)
        var changed = draft
        changed["values"] = values
        return changed
    }
}

public struct RunSetupEngine: Sendable, Equatable, Identifiable {
    public static let autoID = "auto"
    static let shinkaID = "shinka_evolve"

    public let id: String
    /// `nil` for Auto, whose name is a string of the app.
    public let label: String?
    public let isAvailable: Bool
}

/// A model with the one who pays for it.
public struct RunSetupModelChoice: Sendable, Hashable {
    public let name: String
    public let label: String
    public let payment: RunSetupPayment

    /// The connection of the person's key, when a key pays.
    public var keyProvider: String? {
        if case .key(let provider) = payment { provider } else { nil }
    }
}

/// What the person can pick on the review.
public struct RunSetupOptions: Sendable, Equatable {
    public let engines: [RunSetupEngine]
    public let creditModels: [RunSetupModelChoice]
    public let keyModels: [RunSetupModelChoice]

    init(engines: SetupJSON, creditModels: SetupJSON, keyModels: SetupJSON) throws(RunSetupFailure) {
        guard let list = engines["engines"].array, let credit = creditModels["models"].array else {
            throw .unreadable
        }
        self.engines =
            [
                RunSetupEngine(
                    id: RunSetupEngine.autoID, label: nil, isAvailable: engines["auto_available"].bool ?? false)
            ]
            + list.compactMap { engine in
                guard let id = engine["id"].text, id != RunSetupEngine.shinkaID else { return nil }
                return RunSetupEngine(
                    id: id, label: engine["label"].text ?? id, isAvailable: engine["available"].bool ?? false)
            }
        self.creditModels = credit.compactMap { model in
            guard let name = model["value"].text, model["available"].bool == true else { return nil }
            return RunSetupModelChoice(name: name, label: model["label"].text ?? name, payment: .credit)
        }
        self.keyModels = (keyModels["models"].array ?? []).compactMap { model in
            // `provider` is the model's name prefix, not the name of the key's connection.
            guard let name = model["value"].text, let provider = model["byok_provider"].text else { return nil }
            return RunSetupModelChoice(
                name: name, label: model["label"].text ?? name, payment: .key(provider: provider))
        }
    }
}
