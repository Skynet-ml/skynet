import Foundation
import SkynetCore

/// The computer chat that a push names. A push has no text of the chat and no action, so a tap can
/// only open the chat.
struct ComputerPushTarget: Equatable, Sendable {
    enum Signal: String, Sendable {
        case needsYou = "needs_you"
        case done, failed
    }

    let computerID: String
    let chatID: String
    /// Nothing when the push does not say it, or says something that this app does not know.
    let signal: Signal?

    /// Accepts only `/computers/<computer id>/chats/<chat id>` in `path`. For each other path it is
    /// nothing, and the app tries `PushTarget`.
    init?(userInfo: [AnyHashable: Any]) {
        guard let path = userInfo["path"] as? String else { return nil }
        let parts = path.utf8.split(separator: UInt8(ascii: "/"), omittingEmptySubsequences: false)
        guard parts.count == 5, parts[0].isEmpty, parts[1].elementsEqual("computers".utf8),
            parts[3].elementsEqual("chats".utf8), let computer = Self.id(parts[2]), let chat = Self.id(parts[4])
        else { return nil }
        computerID = computer
        chatID = chat
        signal = (userInfo["signal"] as? String).flatMap(Signal.init)
    }

    /// Nothing is decoded, so an encoded trick is never a valid id.
    private static func id(_ bytes: Substring.UTF8View) -> String? {
        guard (1...64).contains(bytes.count), bytes.allSatisfy(isIDByte) else { return nil }
        return String(decoding: bytes, as: UTF8.self)
    }

    private static func isIDByte(_ byte: UInt8) -> Bool {
        switch byte {
        case UInt8(ascii: "a")...UInt8(ascii: "z"), UInt8(ascii: "A")...UInt8(ascii: "Z"),
            UInt8(ascii: "0")...UInt8(ascii: "9"), UInt8(ascii: "-"), UInt8(ascii: "_"):
            true
        default:
            false
        }
    }

    /// What to say when the first content of the chat arrives. A request can have an answer from another
    /// device before the tap; the chat then shows no card.
    func notice(for status: ComputerChatStatus) -> ComputerChatNotice? {
        signal == .needsYou && status.waitingIDs.isEmpty ? .requestClosed : nil
    }

    /// The event id of a push that must go away, because its request has an answer. This push is silent.
    /// The event id of a visible push is its collapse id, so iOS uses it as the request identifier.
    static func answeredEvent(userInfo: [AnyHashable: Any]) -> String? {
        userInfo["answered"] as? String
    }
}
