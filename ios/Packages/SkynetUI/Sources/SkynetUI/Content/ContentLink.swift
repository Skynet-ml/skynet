import Foundation

/// The only links that text from a model or a user can open.
public enum ContentLink {
    /// - Returns: `nil` for every scheme other than `https` and `mailto`. Show such a link as plain text.
    public static func url(_ target: String) -> URL? {
        guard let url = URL(string: target), let scheme = url.scheme?.lowercased() else { return nil }
        switch scheme {
        case "https" where url.host()?.isEmpty == false, "mailto":
            // SFSafariViewController ends the app for a scheme that it does not know, such as "HTTPS".
            return URL(string: scheme + url.absoluteString.dropFirst(scheme.count))
        default:
            return nil
        }
    }
}
