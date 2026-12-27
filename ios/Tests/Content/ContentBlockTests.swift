import SwiftUI
import Testing
import UIKit
import os
import SkynetUI

/// Draws the content blocks in the app. The tests of their logic are in the SkynetUI package.
@Suite(.serialized) @MainActor struct ContentBlockTests {
    // `@Test(arguments:)` reads the list outside the main actor.
    nonisolated static let blocks = [
        "# Title", "A **bold** text, `code` and [a link](https://example.com).", "הטקסט בעברית עם `code`.", "- item\n  1. inner",
        "- [x] done", "> quote", "```python\ndef run(): # הערה\n    pass\n```", "```mermaid\ngraph TD\n```", "$$\\sqrt{x}$$",
        "| a | b |\n| --- | ---: |\n| 1 | A long text that needs more than one line in the cell of this table |", "---",
        "<b>raw</b>",
    ]

    @Test(arguments: blocks, [DynamicTypeSize.large, .accessibility5])
    func drawsEachBlock(text: String, size: DynamicTypeSize) {
        let document = MarkdownDocument(text)
        #expect(document.blocks.count == 1)
        let fitted = fit(MarkdownView(document).dynamicTypeSize(size))
        #expect(fitted.height > 0 && fitted.width <= 320)
    }

    @Test func drawsADiffAndAScoreChart() {
        let diff = UnifiedDiff("--- a/x\n+++ b/y\n@@ -1 +1 @@\n-a\n+b\n\\ No newline at end of file")
        #expect(fit(DiffView(diff)).height > 0)
        #expect(fit(DiffFileView(diff.files[0])).height > 0)
        let scores = ScoreSeries(candidates: [.init(id: 0, score: 0.5), .init(id: 1, score: nil)], baseline: 0.2)
        #expect(fit(ScoreChartView(scores)).height > 200)
        #expect(fit(ScoreChartView(ScoreSeries(candidates: []))).height > 0)
    }

    @Test(arguments: ["javascript:alert(1)", "file:///etc/hosts", "http://example.com", "skynet-ios://run"])
    func refusesALink(target: String) {
        #expect(ContentLink.url(target) == nil)
        let blocks = MarkdownDocument("[label](\(target))").blocks
        guard case .paragraph(let text)? = blocks.first?.content else {
            Issue.record("no paragraph")
            return
        }
        #expect(text.runs.map(\.text) == ["label"] && text.runs.allSatisfy { $0.link == nil })
    }

    @Test func remoteImageMakesNoRequest() async throws {
        #expect(URLProtocol.registerClass(RequestSpy.self))
        defer { URLProtocol.unregisterClass(RequestSpy.self) }
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 320, height: 640))
        let text = "![A chart](https://\(RequestSpy.host)/a.png) and <img src=\"https://\(RequestSpy.host)/b.png\">"
        window.rootViewController = UIHostingController(rootView: MarkdownView(MarkdownDocument(text)))
        window.isHidden = false
        window.layoutIfNeeded()
        try await Task.sleep(for: .milliseconds(500))
        #expect(RequestSpy.count.withLock { $0 } == 0)

        // The spy sees a request that somebody makes.
        let url = try #require(URL(string: "https://\(RequestSpy.host)/c.png"))
        _ = try? await URLSession.shared.data(from: url)
        #expect(RequestSpy.count.withLock { $0 } > 0)
    }

    private func fit(_ view: some View) -> CGSize {
        UIHostingController(rootView: view)
            .sizeThatFits(in: CGSize(width: 320, height: CGFloat.greatestFiniteMagnitude))
    }
}

/// Counts the requests to one host and stops them.
private final class RequestSpy: URLProtocol {
    static let host = "images.example.com"
    static let count = OSAllocatedUnfairLock(initialState: 0)

    override class func canInit(with request: URLRequest) -> Bool {
        guard request.url?.host() == host else { return false }
        count.withLock { $0 += 1 }
        return true
    }

    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        client?.urlProtocol(self, didFailWithError: URLError(.cancelled))
    }

    override func stopLoading() {}
}
