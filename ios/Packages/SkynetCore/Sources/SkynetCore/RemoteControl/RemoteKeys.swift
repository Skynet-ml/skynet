import Foundation

#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

let publicKeyByteCount = 65
let signatureByteCount = 64
public let remoteControlVersions = [1]

/// A P-256 key that can sign. The app target has the Secure Enclave one.
public protocol RemoteKeySigner: Sendable {
    /// The X9.63 uncompressed form, 65 bytes.
    var publicKey: Data { get }

    /// Signs with ECDSA and SHA-256. Returns `r` and `s`, 32 bytes each.
    func signature(for data: Data) async throws -> Data
}

#if DEBUG
/// A key in normal memory, for Linux tests and the simulator. A release build does not have it.
public struct SoftwareKeySigner: RemoteKeySigner {
    private let signing: P256.Signing.PrivateKey

    public init() {
        signing = P256.Signing.PrivateKey()
    }

    public init(rawRepresentation: Data) throws {
        signing = try P256.Signing.PrivateKey(rawRepresentation: rawRepresentation)
    }

    public var publicKey: Data { signing.publicKey.x963Representation }

    public func signature(for data: Data) async throws -> Data {
        try signing.signature(for: data).rawRepresentation
    }
}
#endif

/// Checks an ECDSA P-256 signature over canonical bytes.
public func verifyRemoteSignature(_ signature: Data, of data: Data, publicKey: Data) throws {
    try checkPublicKey(publicKey)
    guard signature.count == signatureByteCount,
        let key = try? P256.Signing.PublicKey(x963Representation: publicKey),
        let parsed = try? P256.Signing.ECDSASignature(rawRepresentation: signature),
        key.isValidSignature(parsed, for: data)
    else { throw RemoteControlError.badSignature }
}

/// Refuses each form but the uncompressed one, and a point that is not on the curve.
func checkPublicKey(_ key: Data) throws {
    guard key.count == publicKeyByteCount, key.first == 4,
        (try? P256.Signing.PublicKey(x963Representation: key)) != nil
    else { throw RemoteControlError.badKey }
}

public func remoteComputerID(for computerKey: Data) -> String {
    var bytes = CanonicalBytes("skynet-remote/computer-id")
    bytes.add(computerKey)
    return deviceID(bytes.data)
}

public func remotePhoneID(deviceKey: Data, commandKey: Data) -> String {
    var bytes = CanonicalBytes("skynet-remote/phone-id")
    bytes.add(deviceKey)
    bytes.add(commandKey)
    return deviceID(bytes.data)
}

/// The first 160 bits of the hash, in lowercase base32.
private func deviceID(_ data: Data) -> String {
    let alphabet = Array("abcdefghijklmnopqrstuvwxyz234567")
    var out = ""
    var buffer = 0
    var bits = 0
    for byte in Data(SHA256.hash(data: data)).prefix(20) {
        buffer = (buffer << 8 | Int(byte)) & 0xFFF
        bits += 8
        while bits >= 5 {
            bits -= 5
            out.append(alphabet[buffer >> bits & 31])
        }
    }
    return out
}

/// Chooses the highest common version. With none, names the side whose newest version is older.
func chooseVersion(computer: [Int], phone: [Int]) throws -> Int {
    if let common = computer.last(where: phone.contains) { return common }
    throw phone.last ?? 0 < computer.last ?? 0 ? RemoteControlError.updatePhone : .updateComputer
}

/// Two clocks, so that sleep or a changed wall clock cannot extend a time limit.
struct RemoteClock: Sendable {
    var steady: @Sendable () -> TimeInterval
    var wall: @Sendable () -> TimeInterval

    static let system: RemoteClock = {
        let start = ContinuousClock.now
        return RemoteClock(
            steady: { (ContinuousClock.now - start) / .seconds(1) },
            wall: { Date().timeIntervalSince1970 }
        )
    }()
}

/// A time limit that ends when either clock reaches it.
struct Deadline: Sendable {
    private let seconds: TimeInterval
    private let clock: RemoteClock
    private let steadyStart: TimeInterval
    private let wallStart: TimeInterval

    init(seconds: TimeInterval, clock: RemoteClock) {
        self.seconds = seconds
        self.clock = clock
        steadyStart = clock.steady()
        wallStart = clock.wall()
    }

    var passed: Bool {
        clock.steady() - steadyStart >= seconds || clock.wall() - wallStart >= seconds
    }
}
