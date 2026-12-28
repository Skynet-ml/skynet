import Foundation
import SkynetCore
import Testing

private final class BundleMark {}

/// Reads the payloads that `xcrun simctl push` sends.
@Suite struct PushPayloadTests {
    private static let run = PushTarget.run("3f0c1a52-7f7e-4a07-9f0b-0d3a1f2b4c5d")
    private static let chat = PushTarget.chat("8d2b6c1e-0f4a-4e57-b1c9-5a7e3d9f2b10")

    @Test(arguments: [
        ("chat-approval", chat), ("chat-question", chat), ("chat-answer", chat),
        ("run-finished", run), ("run-failed", run), ("run-near-limit", run),
        ("no-path", .inbox), ("unknown-path", .inbox), ("outside-path", .inbox), ("encoded-path", .inbox),
    ])
    func opensItsScreen(name: String, target: PushTarget) throws {
        let url = try #require(Bundle(for: BundleMark.self).url(forResource: "push-\(name)", withExtension: "json"))
        let payload = try JSONSerialization.jsonObject(with: Data(contentsOf: url))
        let userInfo = try #require(payload as? [AnyHashable: Any])
        #expect(PushTarget(userInfo: userInfo) == target)
    }
}
