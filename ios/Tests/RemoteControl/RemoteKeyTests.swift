import CryptoKit
import Foundation
import LocalAuthentication
import SkynetCore
import Testing

@testable import Skynet

/// Checks CryptoKit on iOS with the vectors that Python made. The whole
/// protocol runs in the tests of the `SkynetCore` package.
@Suite struct RemoteKeyTests {
    private struct Vectors: Decodable {
        struct Session: Decodable { let answer, phone_signature_bytes: String }

        let keys: [String: String]
        let session: Session
    }

    private struct Answer: Decodable { let signature: String }

    private static var isRealDevice: Bool {
        #if targetEnvironment(simulator)
        false
        #else
        SecureEnclave.isAvailable
        #endif
    }

    @Test(.enabled(if: !isRealDevice, "A phone cannot read the files of the Mac"))
    func acceptsTheSignatureOfPython() throws {
        let file = URL(fileURLWithPath: #filePath)
            .appendingPathComponent("../../../../contracts/remote-control/vectors/pairing.json").standardizedFileURL
        let vectors = try JSONDecoder().decode(Vectors.self, from: Data(contentsOf: file))
        let answer = try JSONDecoder().decode(Answer.self, from: Data(vectors.session.answer.utf8))
        let base64 = answer.signature.replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
        let signature = try #require(Data(base64Encoded: base64 + "=="))
        let key = try #require(vectors.keys["device"])
        let signed = data(hex: vectors.session.phone_signature_bytes)
        try verifyRemoteSignature(signature, of: signed, publicKey: data(hex: key))
        #expect(throws: RemoteControlError.badSignature) {
            try verifyRemoteSignature(signature, of: signed + [0], publicKey: data(hex: key))
        }
    }

    @Test(.enabled(if: isRealDevice, "The simulator has no real Secure Enclave"))
    func deviceKeySignsWithNoQuestion() async throws {
        let key = try SecureEnclaveDeviceKey(dataRepresentation: SecureEnclaveDeviceKey().dataRepresentation)
        let text = Data("test".utf8)
        try verifyRemoteSignature(await key.signature(for: text), of: text, publicKey: key.publicKey)
    }

    @Test(.enabled(if: isRealDevice, "The simulator has no real Secure Enclave"))
    func commandKeyIsLockedBeforeThePersonOpensIt() async throws {
        let key = try SecureEnclaveCommandKey()
        await #expect(throws: SecureEnclaveKeyError.locked) { try await key.signature(for: Data("test".utf8)) }
    }

    /// The Secure Enclave itself must refuse the key when nobody showed that they are there.
    @Test(.enabled(if: isRealDevice, "The simulator has no real Secure Enclave"))
    func commandKeyNeedsThePersonInTheSecureEnclave() throws {
        let context = LAContext()
        context.interactionNotAllowed = true
        defer { context.invalidate() }
        let key = try SecureEnclave.P256.Signing.PrivateKey(
            dataRepresentation: SecureEnclaveCommandKey().dataRepresentation, authenticationContext: context)
        #expect(throws: (any Error).self) { try key.signature(for: Data("test".utf8)) }
    }

    private func data(hex: String) -> Data {
        let digits = Array(hex.utf8)
        return Data(
            stride(from: 0, to: digits.count, by: 2).compactMap {
                UInt8(String(decoding: digits[$0..<$0 + 2], as: UTF8.self), radix: 16)
            })
    }
}
