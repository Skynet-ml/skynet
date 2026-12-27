import Foundation

/// The names of server parts that did not exist when this file was written. All assumptions are here,
/// so a change of a name changes only this file.
///
/// The review and submit routes (SKY-1718), the phone sign-in to GitHub (SKY-1704) and the consent
/// answer (SKY-1740) are assumed. A name that stays unknown makes a start impossible, never wrong:
/// - a review with no `revision` cannot be read;
/// - a model with no known payment source asks the person to choose one;
/// - a secret with no id counts as a secret that is not saved.
enum RunSetupContract {
    // MARK: Review

    /// The role of the model that the person can change on the phone: the web setup's reflection model.
    static let mainRole = "reflection"

    static func review(_ json: SetupJSON) throws(RunSetupFailure) -> RunSetupReview {
        guard let revision = json["revision"].int else { throw .unreadable }
        let sharedChoices = choices(json["payment_choices"])
        let models = (json["models"].array ?? []).compactMap { model -> RunSetupModel? in
            guard let role = model["role"].text, let name = model["name"].text else { return nil }
            return RunSetupModel(
                role: role, name: name, payment: payment(model),
                choices: choices(model["payment_choices"]) ?? sharedChoices ?? [])
        }
        let secrets = (json["secrets"].array ?? []).compactMap { secret -> RunSetupSecret? in
            guard let name = secret["name"].text ?? secret.text else { return nil }
            return RunSetupSecret(name: name, id: secret["id"].text)
        }
        let missing = json["missing"].strings.map { RunSetupField($0) }
        var parts = (json["unsupported"].array ?? []).compactMap { part in
            (part["code"].text ?? part.text).map { RunSetupDesktopPart($0, name: part["name"].text) }
        }
        if missing.contains(.localFolder) { parts.append(.localFolder) }
        parts += secrets.filter { $0.id == nil }.map { .newSecret(name: $0.name) }
        // The phone does not show or change the settings of this engine.
        if json["engine"].string == RunSetupEngine.shinkaID { parts.append(.shinkaEvolve) }
        return RunSetupReview(
            revision: revision,
            goal: json["goal"].text,
            repository: json["repository"].text,
            branch: json["branch"].text,
            editablePaths: json["editable_paths"].strings,
            metric: json["metric"].text,
            inputs: RunSetupInputs(
                rowCount: json["inputs"]["row_count"].int, label: json["inputs"]["label"].text,
                fields: json["inputs"]["fields"].strings),
            engine: json["engine"].text,
            models: models,
            missing: missing,
            desktopParts: parts.reduce(into: []) { if !$0.contains($1) { $0.append($1) } },
            secrets: secrets,
            limitCents: json["max_cost_cents"].int)
    }

    private static func choices(_ json: SetupJSON) -> [RunSetupPaymentChoice]? {
        json.array?.compactMap { choice in
            payment(choice).map {
                RunSetupPaymentChoice(
                    payment: $0, label: choice["label"].text, last4: choice["last4"].text,
                    works: choice["works"].bool ?? true)
            }
        }
    }

    private static func payment(_ json: SetupJSON) -> RunSetupPayment? {
        switch json["token_source"].string {
        case "managed": .credit
        case "byok": json["byok_provider"].text.map { .key(provider: $0) }
        default: nil
        }
    }

    // MARK: Submit

    static func submit(_ start: RunSetupPendingStart) throws(RunSetupFailure) -> RunSetupRequest {
        try RunSetupRequest(
            .post, ["wizard", "setup-draft", "submit"],
            // The phone holds the edit lease. A query field that the server does not know changes nothing.
            query: [("writer", start.writer)],
            body: [
                "conversation_id": start.conversationID,
                "revision": start.revision,
                "max_cost_cents": start.limitCents,
                "models": start.payments.map { model in
                    var fields: [String: Any] = ["role": model.role, "name": model.name]
                    fields.merge(model.payment.fields) { $1 }
                    return fields
                },
                "secret_ids": start.secretIDs,
            ],
            idempotencyKey: start.key)
    }

    static func runID(_ json: SetupJSON) throws(RunSetupFailure) -> String {
        guard let id = json["optimization_id"].text else { throw .unreadable }
        return id
    }

    // MARK: Error codes

    static let changedRevision: Set<String> = ["wizard.setup_draft.stale", "wizard.setup_draft.revision_changed"]
    static let incomplete = "wizard.setup_draft.incomplete"
    static let unsupported = "wizard.setup_draft.unsupported"
    static let consent = "ai_consent.required"

    // MARK: GitHub sign-in

    static func gitHubStart(client: String) throws(RunSetupFailure) -> RunSetupRequest {
        try RunSetupRequest(.post, ["connectors", "github", "oauth", "start"], body: ["client": client])
    }

    /// The names of the callback values. The web callback uses the `oauth_` names.
    static let callbackState = ["state", "oauth_state"]
    static let callbackCode = ["code", "oauth_code"]
    static let callbackError = ["error", "connector_error"]
}
