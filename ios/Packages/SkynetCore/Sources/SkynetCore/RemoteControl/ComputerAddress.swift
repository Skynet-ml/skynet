/// How the phone reaches a computer. The person sees only this.
public enum RouteKind: Sendable {
    /// The same local network.
    case direct
    /// A private network, such as Tailscale.
    case privateNetwork
    /// Our server.
    case server
}

/// A private IPv4 address where a computer listens. It has no other value, so the phone cannot
/// connect to a public address or to a name that a DNS server can change.
public struct ComputerAddress: Hashable, Codable, Sendable {
    public let host: String
    public let port: UInt16
    public let kind: RouteKind

    private enum CodingKeys: CodingKey { case host, port }

    public init?(host: String, port: UInt16) {
        let parts = host.split(separator: ".", omittingEmptySubsequences: false).compactMap { UInt8($0) }
        // The comparison refuses other forms of the same number, such as "010".
        guard port != 0, parts.count == 4, parts.map(String.init).joined(separator: ".") == host else { return nil }
        switch (parts[0], parts[1]) {
        case (10, _), (172, 16...31), (192, 168): kind = .direct
        // The computer reports this range only for its Tailscale adapter.
        case (100, 64...127): kind = .privateNetwork
        default: return nil
        }
        self.host = host
        self.port = port
    }

    public init(from decoder: any Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        guard let address = ComputerAddress(
            host: try values.decode(String.self, forKey: .host),
            port: try values.decode(UInt16.self, forKey: .port))
        else {
            throw DecodingError.dataCorrupted(
                .init(codingPath: decoder.codingPath, debugDescription: "Not a private IPv4 address"))
        }
        self = address
    }
}
