import Foundation

/// The names of the review and the submit of a setup (SKY-1718). The server's side is
/// `backend/core/api/setup_draft_request.py`. The consent code (SKY-1740) is assumed.
///
/// An unknown name makes a start impossible, never wrong.
enum RunSetupContract {
    // MARK: Review

    /// The role of the model that the person can change on the phone.
    static let mainRole = "reflection_model"

    static func review(_ json: SetupJSON) throws(RunSetupFailure) -> RunSetupReview {
        guard let revision = json["revision"].int, let ready = json["ready"].bool else { throw .unreadable }
        let models = (json["models"].array ?? []).compactMap { model -> RunSetupModel? in
            guard let role = model["role"].text, let name = model["name"].text else { return nil }
            return RunSetupModel(
                role: role, name: name, payment: payment(model["current"]),
                choices: (model["choices"].array ?? []).compactMap { payment($0) })
        }
        let secrets = json["secrets"].array ?? []
        var missing = json["missing"].strings.map { RunSetupField($0) }
        let unsupported = json["unsupported"].strings
        var parts = unsupported.map { RunSetupDesktopPart($0) }
        if missing.contains(.localFolder) { parts.append(.localFolder) }
        parts += secrets.compactMap { secret in
            guard let name = secret["name"].text else { return nil }
            return switch secret["issue"].string {
            case "host_not_approved": .secretHost(name: name)
            case nil where secret["saved_secret_id"].text != nil: nil
            default: .newSecret(name: name)
            }
        }
        let metric = json["metric"], inputs = json["inputs"]
        // The rule of `RunSetup.repository_blocks`. For another error, `ready` can be false only for another reason.
        let repositoryError = json["repository_error"].string
        let repositoryBlocks = repositoryError.map { refusals.contains($0) || missing.contains(.metric) } ?? false
        let hasIssue = !missing.isEmpty || !parts.isEmpty
        // The server reads no repository after an error, and none for a setup with one of these problems. Then it
        // also lists a metric as missing that can be in the repository.
        if repositoryError != nil || missing.contains(.repository)
            || unsupported.contains(where: { $0 != "repository_secrets" })
        {
            missing.removeAll { $0 == .metric }
        }
        return RunSetupReview(
            revision: revision,
            goal: json["goal"].text,
            repository: json["repository"].text,
            branch: json["branch"].text,
            editablePaths: json["editable_paths"].strings,
            metric: metric["text"].text ?? (metric["command"].array != nil ? metric["command"].strings.joined(separator: " ") : nil),
            inputs: inputs["needed"].bool == true
                ? RunSetupInputs(
                    rowCount: inputs["rows"].int, label: inputs["label"].text,
                    fields: inputs["input_fields"].strings)
                : nil,
            engine: json["engine"].text,
            models: models,
            missing: unique(missing),
            desktopParts: unique(parts),
            isReadOnlyHere: unsupported.contains("typed_secrets"),
            savedSecretIDs: secrets.compactMap { $0["saved_secret_id"].text },
            // Also for a setup that is not ready with no reason that this version knows.
            repositoryProblem: !ready && (repositoryBlocks || !hasIssue)
                ? RunSetupProblem(.refused(status: 0, code: repositoryError)) : nil,
            limitCents: json["max_cost_cents"].int)
    }

    private static func unique<Value: Hashable>(_ values: [Value]) -> [Value] {
        var seen: Set<Value> = []
        return values.filter { seen.insert($0).inserted }
    }

    private static func payment(_ json: SetupJSON) -> RunSetupPayment? {
        switch json["token_source"].string {
        case "managed": .credit
        case "byok": json["byok_provider"].text.map { .key(provider: $0) }
        default: nil
        }
    }

    // MARK: Submit

    /// The server refuses each other field.
    static func submit(_ start: RunSetupPendingStart) throws(RunSetupFailure) -> RunSetupRequest {
        try RunSetupRequest(
            .post, ["wizard", "setup-draft", "submit"],
            body: [
                "conversation_id": start.conversationID,
                "revision": start.revision,
                "max_cost_cents": start.limitCents,
                "payments": start.payments.map { model in
                    var fields: [String: Any] = ["role": model.role]
                    fields.merge(model.payment.fields) { $1 }
                    return fields
                },
                "saved_secret_ids": start.secretIDs,
                // The phone holds the edit lease.
                "writer": start.writer,
            ],
            idempotencyKey: start.key,
            // The server checks the repository and the metric in a sandbox before it answers.
            timeout: 300)
    }

    static func runID(_ json: SetupJSON) throws(RunSetupFailure) -> String {
        guard let id = json["optimization_id"].text else { throw .unreadable }
        return id
    }

    // MARK: Error codes

    /// The host says that the repository is not there, or that Skynet may not read it.
    private static let refusals: Set<String> = ["connectors.not_found", "connectors.rejected"]
    /// The setup is not the one that the person saw: another revision, other models or other secrets.
    static let changed: Set<String> = [
        "wizard.setup_draft.changed", "wizard.setup_draft.payments", "wizard.setup_draft.secrets",
        "wizard.setup_draft.not_found", "secrets.not_found", "secrets.network_only",
    ]
    /// The first request with the key still works on the server.
    static let working: Set<String> = ["wizard.setup_draft.submitting", "budget.pending"]
    static let incomplete = "wizard.setup_draft.incomplete"
    static let unsupported = "wizard.setup_draft.unsupported"
    static let consent = "ai_consent.required"
}
