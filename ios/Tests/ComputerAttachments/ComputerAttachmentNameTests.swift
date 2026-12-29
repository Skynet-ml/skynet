import Testing

@testable import Skynet

@Suite struct ComputerAttachmentNameTests {
    @Test(arguments: [
        ("notes.txt", "notes.txt"),
        ("שלום עולם.pdf", "שלום עולם.pdf"),
        ("../../etc/passwd", ".._.._etc_passwd"),
        (#"C:\a?.txt"#, "C__a_.txt"),
        ("Screenshot 9.41.07\u{202F}PM.png", "Screenshot 9.41.07 PM.png"),
        ("in\u{202E}voice\u{200B}\u{FE0F}\u{3164}\n.txt", "invoice.txt"),
        ("  a. . ", "a"),
        ("nul.txt", "_nul.txt"),
        ("COM¹", "_COM¹"),
        ("console.txt", "console.txt"),
        ("..", "file"),
        ("", "file"),
    ])
    func theNameIsSafe(_ name: String, _ safe: String) {
        #expect(ComputerAttachmentName.safe(name) == safe)
    }

    @Test func aLongNameKeepsItsType() {
        let name = ComputerAttachmentName.safe(String(repeating: "א", count: 300) + ".pdf")
        #expect(name.unicodeScalars.count == 255 && name.hasSuffix("א.pdf"))
    }

    @Test(arguments: [
        ("Text/Plain", "text/plain"), ("text/plain; charset=utf-8", "application/octet-stream"),
        ("", "application/octet-stream"),
    ])
    func theTypeHasTheFormOfTheProtocol(_ type: String, _ safe: String) {
        #expect(ComputerAttachmentName.safeType(type) == safe)
    }
}
