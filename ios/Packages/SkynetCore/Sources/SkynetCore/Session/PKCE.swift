import Foundation

#if canImport(CryptoKit)
import CryptoKit
#endif

/// The proof that the app that asked for a link code is the app that uses it (RFC 7636).
enum PKCE {
    /// 32 random bytes from the system's secure generator, as 43 characters.
    static func verifier() -> String {
        base64URL(Data((0..<32).map { _ in UInt8.random(in: .min ... .max) }))
    }

    static func base64URL(_ data: Data) -> String {
        data.base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }

    #if canImport(CryptoKit)
    static func challenge(for verifier: String) -> String {
        base64URL(Data(SHA256.hash(data: Data(verifier.utf8))))
    }
    #endif
}
