#if canImport(UIKit)
import SafariServices
import SwiftUI

/// The one place that opens a link of a message, a result or a file.
@MainActor
enum ContentBrowser {
    static let action = OpenURLAction { open($0) }

    private static weak var page: SFSafariViewController?

    /// Closes the open page. Without an animation, so that a sheet below it can close at the same time.
    static func close() {
        page?.dismiss(animated: false)
    }

    private static func open(_ target: URL) -> OpenURLAction.Result {
        guard let url = ContentLink.url(target.absoluteString) else { return .discarded }
        guard url.scheme == "https", let presenter else { return .systemAction }
        let page = SFSafariViewController(url: url)
        self.page = page
        presenter.present(page, animated: !UIAccessibility.isReduceMotionEnabled)
        return .handled
    }

    /// The top screen. A sheet of the message row would close when its list reuses the row.
    private static var presenter: UIViewController? {
        let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
        let scene = scenes.first { $0.activationState == .foregroundActive } ?? scenes.first
        var top = scene?.keyWindow?.rootViewController
        while let next = top?.presentedViewController, !next.isBeingDismissed { top = next }
        return top
    }
}
#endif
