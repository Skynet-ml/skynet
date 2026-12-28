/// Why the server did not delete the account. The raw value is the string key.
public enum AccountDeletionNotice: String, CaseIterable, Sendable {
    /// The screen adds a link to the Runs tab.
    case runsActive = "mobile.delete_account.runs_active"
    /// It ends by itself in some minutes.
    case imageActive = "mobile.delete_account.image_active"
    case storageUnavailable = "mobile.delete_account.storage_unavailable"
    case failed = "mobile.delete_account.failed"

    public init(code: String?) {
        switch code {
        case "accounts.deletion_runs_active": self = .runsActive
        case "accounts.deletion_image_active": self = .imageActive
        case "accounts.deletion_storage_unavailable": self = .storageUnavailable
        default: self = .failed
        }
    }
}
