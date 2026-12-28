import AuthenticationServices
import SkynetCore
import SwiftUI

/// The system sign-in sheet for GitHub.
@MainActor
final class GitHubSheet: NSObject, GitHubSignInSheet, ASWebAuthenticationPresentationContextProviding {
    /// The system does not keep the session alive.
    private var session: ASWebAuthenticationSession?
    private var onClose: (() -> Void)?

    /// For `closesForNewScreen`. A closed sheet reads as a sign-in that the person cancelled.
    var isOpen: Binding<Bool> {
        Binding(
            get: { @MainActor in self.session != nil },
            set: { @MainActor isOpen in if !isOpen { self.onClose?() } })
    }

    func open(_ url: URL, callbackScheme: String) async throws -> URL? {
        // A stream takes a second end without harm. A failed start can end it from both sides.
        let (answers, answer) = AsyncThrowingStream<URL, any Error>.makeStream()
        let session = ASWebAuthenticationSession(
            url: url, callback: .customScheme(callbackScheme)
        ) { @Sendable url, error in
            // The system does not promise the main thread here.
            if let url { answer.yield(url) }
            answer.finish(throwing: error)
        }
        session.presentationContextProvider = self
        self.session = session
        onClose = { answer.finish() }
        defer {
            session.cancel()
            self.session = nil
            onClose = nil
        }
        if !session.start() { answer.finish(throwing: URLError(.cancelled)) }
        do {
            for try await url in answers { return url }
            return nil
        } catch let error as ASWebAuthenticationSessionError where error.code == .canceledLogin {
            return nil
        }
    }

    func presentationAnchor(for session: ASWebAuthenticationSession) -> ASPresentationAnchor {
        let windows = UIApplication.shared.connectedScenes.compactMap { ($0 as? UIWindowScene)?.keyWindow }
        return windows.first ?? ASPresentationAnchor()
    }
}
