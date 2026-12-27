import Foundation

/// A dotted version number. A missing part counts as zero, so 1.2 equals 1.2.0.
public struct AppVersion: Comparable, Sendable {
    private let parts: [Int]

    public init?(_ text: String) {
        let fields = text.split(separator: ".", omittingEmptySubsequences: false)
        let numbers = fields.compactMap { field in
            field.allSatisfy { $0.isASCII && $0.isNumber } ? Int(field) : nil
        }
        guard numbers.count == fields.count, numbers.count <= 3 else { return nil }
        parts = numbers + Array(repeating: 0, count: 3 - numbers.count)
    }

    public static func < (left: Self, right: Self) -> Bool {
        left.parts.lexicographicallyPrecedes(right.parts)
    }
}

/// Asks the server for the oldest version that can still start.
public struct MinimumVersionCheck: Sendable {
    private struct Config: Decodable {
        let minimumVersion: String?

        private enum CodingKeys: String, CodingKey { case minimumVersion = "minimum_version" }
    }

    private let transport: any SessionTransport

    public init(transport: any SessionTransport) {
        self.transport = transport
    }

    /// Returns true only when the server names a higher version. Each failure returns false, because
    /// a broken check must not lock people out. Run it beside the normal start; do not wait for it.
    public func updateIsRequired(installed: String) async -> Bool {
        guard let response = try? await transport.send(.mobileConfig),
            response.status == 200,
            let config = try? JSONDecoder().decode(Config.self, from: response.body),
            let minimum = config.minimumVersion.flatMap(AppVersion.init),
            let installed = AppVersion(installed)
        else { return false }
        return installed < minimum
    }
}
