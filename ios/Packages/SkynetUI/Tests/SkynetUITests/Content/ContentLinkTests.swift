import Foundation
import Testing
@testable import SkynetUI

@Suite struct ContentLinkTests {
    @Test(arguments: ["https://example.com", "HTTPS://example.com/a?b=c#d", "mailto:a@example.com"])
    func opens(target: String) {
        let scheme = ContentLink.url(target)?.scheme
        // The system browser view ends the app for "HTTPS".
        #expect(scheme == "https" || scheme == "mailto")
    }

    @Test(arguments: [
        "javascript:alert(1)", "JavaScript:alert(1)", " javascript:alert(1)", "java\tscript:alert(1)", "file:///etc/passwd",
        "http://example.com", "data:text/html,x", "skynet-ios://run/1", "tel:123", "//example.com", "/a", "a.md", "", "https:",
        "https:///x", "ftp://example.com",
    ])
    func refuses(target: String) {
        #expect(ContentLink.url(target) == nil)
        let runs = MarkdownDocument("[label](<\(target)>)").blocks.first?.inline?.runs
        #expect(runs?.map(\.text) == ["label"])
        #expect(runs?.allSatisfy { $0.link == nil } == true)
    }

    @Test func remoteImageBecomesItsLink() {
        let runs = MarkdownDocument("![A chart](https://example.com/c.png) ![](https://example.com/d.png)").blocks[0].inline!.runs
        #expect(runs.map(\.text) == ["A chart", " ", "https://example.com/d.png"])
        #expect(runs.map(\.link?.absoluteString) == ["https://example.com/c.png", nil, "https://example.com/d.png"])
    }

    @Test func imageWithARefusedAddressShowsTheAddress() {
        let runs = MarkdownDocument("![A chart](http://example.com/c.png)").blocks[0].inline!.runs
        #expect(runs.map(\.text).joined() == "A chart (http://example.com/c.png)")
        #expect(runs.allSatisfy { $0.link == nil })
    }

    @Test func imageInALinkKeepsTheTextOfBoth() {
        let runs = MarkdownDocument("[![alt](https://example.com/i.png) text](https://example.com)").blocks[0].inline!.runs
        #expect(runs.map(\.link?.absoluteString) == ["https://example.com/i.png", "https://example.com"])
    }
}
