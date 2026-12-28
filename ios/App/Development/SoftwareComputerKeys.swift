#if DEBUG
import Foundation
import SkynetCore

extension ComputerKeyMaker {
    /// Keys in normal memory for the tests. The simulator cannot ask Face ID for them.
    static let software = ComputerKeyMaker(
        device: { saved in
            let data = saved ?? newKey()
            return (try SoftwareKeySigner(rawRepresentation: data), data)
        },
        command: { try SoftwareCommandKey(dataRepresentation: $0 ?? newKey()) })

    private static func newKey() -> Data { Data([0] + (1..<32).map { _ in UInt8.random(in: 0...255) }) }
}

/// As the real key, it signs only while it is open.
actor SoftwareCommandKey: ComputerCommandKey {
    nonisolated let dataRepresentation: Data
    private nonisolated let signer: SoftwareKeySigner
    private(set) var isOpen = false

    nonisolated var publicKey: Data { signer.publicKey }

    init(dataRepresentation: Data) throws {
        self.dataRepresentation = dataRepresentation
        signer = try SoftwareKeySigner(rawRepresentation: dataRepresentation)
    }

    func open(reason: String) async throws { isOpen = true }
    func end() async { isOpen = false }

    func signature(for data: Data) async throws -> Data {
        guard isOpen else { throw UnlockFailure.cancelled }
        return try await signer.signature(for: data)
    }
}
#endif
