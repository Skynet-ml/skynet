import Foundation

/// The only links that text from a model or a user can open.
public enum ContentLink {
    /// - Returns: `nil` for every scheme other than `https` and `mailto`. Show such a link as plain text.
    public static func url(_ target: String) -> URL? {
        guard let url = URL(string: target), let scheme = url.scheme?.lowercased() else { return nil }
        switch scheme {
        case "https": return url.host()?.isEmpty == false ? url : nil
        case "mailto": return url
        default: return nil
        }
    }
}
