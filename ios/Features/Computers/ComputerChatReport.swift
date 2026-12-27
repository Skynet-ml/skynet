import Foundation

/// The mail to support about an answer of a computer chat. It has ids only: the person decides
/// what else to write.
enum ComputerChatReport {
    /// The same address as `LEGAL_CONFIG.contactEmail` on the web.
    static let address = "support@skynetml.com"

    static func mail(subject: String, computerID: String, chatID: String, answerID: String) -> URL? {
        let body = "computer: \(computerID)\r\nchat: \(chatID)\r\nanswer: \(answerID)\r\n\r\n"
        guard let subject = encoded(subject), let body = encoded(body) else { return nil }
        return URL(string: "mailto:\(address)?subject=\(subject)&body=\(body)")
    }

    /// An id comes from the computer, so it must not add a field to the mail.
    private static func encoded(_ text: String) -> String? {
        let letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
        return text.addingPercentEncoding(withAllowedCharacters: CharacterSet(charactersIn: letters))
    }
}
