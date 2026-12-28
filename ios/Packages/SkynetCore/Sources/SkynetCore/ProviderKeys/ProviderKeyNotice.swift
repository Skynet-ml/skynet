/// Why the server refused an action on a key. It never holds the server's text.
public enum ProviderKeyFailure: Equatable, Sendable {
    /// The provider said no, or the key has characters that no provider takes.
    case rejected
    /// The provider gave no answer to the server.
    case notChecked
    case tooMany
    case alreadyDeleted
    /// The server cannot open the saved key.
    case unreadable
    case request(RequestFailure)

    init(_ response: SessionResponse) {
        self = Self(code: ServerProblem(body: response.body).code) ?? .request(RequestFailure(response))
    }

    /// Returns nil for a code that is not about a key.
    init?(code: String?) {
        switch code {
        case "billing.byok_key_rejected": self = .rejected
        case "billing.byok_key_unverifiable": self = .notChecked
        case "billing.byok_too_many_keys": self = .tooMany
        case "billing.byok_key_not_found": self = .alreadyDeleted
        case "billing.byok_key_undecryptable": self = .unreadable
        default: return nil
        }
    }

    public var textKey: String {
        switch self {
        case .rejected: "mobile.provider_keys.error.rejected"
        case .notChecked: "mobile.provider_keys.error.not_checked"
        case .tooMany: "mobile.provider_keys.error.too_many"
        case .alreadyDeleted: "mobile.provider_keys.error.already_deleted"
        case .unreadable: "mobile.provider_keys.error.unreadable"
        case .request(let failure): failure.textKey
        }
    }
}

/// What the key list says about the last action.
public enum ProviderKeyNotice: Equatable, Sendable {
    case added
    case works
    /// No answer arrived, and the new list does not show the key. The app never sends the key again by itself.
    case addIsUnknown
    case failed(ProviderKeyFailure)

    public var textKey: String {
        switch self {
        case .added: "mobile.provider_keys.notice.added"
        case .works: "mobile.provider_keys.notice.works"
        case .addIsUnknown: "mobile.provider_keys.notice.add_unknown"
        case .failed(let failure): failure.textKey
        }
    }
}
