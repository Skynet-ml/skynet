import Foundation
import SkynetCore
import SkynetUI
import SwiftUI
import Testing
import UIKit
@testable import Skynet

/// The run's texts go through the content views of SkynetUI. SkynetCore does not know them, so this is the
/// one place that can test both together.
@Suite @MainActor struct RunFileTests {
    private static let patch = """
        diff --git a/new b/new
        new file mode 100644
        --- /dev/null
        +++ b/new
        @@ -0,0 +1 @@
        +x
        diff --git a/old name.txt b/new name.txt
        rename from old name.txt
        rename to new name.txt
        diff --git a/gone b/gone
        deleted file mode 100644
        --- a/gone
        +++ /dev/null
        @@ -1 +0,0 @@
        -x
        diff --git a/pic b/pic
        Binary files a/pic and b/pic differ
        diff --git a/ש.sql b/ש.sql
        --- a/ש.sql
        +++ b/ש.sql
        @@ -1,2 +1,2 @@
        --- c
        +++ d
         e

        """

    @Test func theDiffViewReadsEachChange() async throws {
        let changes = try await changes()
        let files = try changes.map { change in
            let files = UnifiedDiff(change.unifiedDiff).files
            #expect(files.count == 1)
            return try #require(files.first)
        }
        #expect(files.map(\.path) == ["new", "new name.txt", "gone", "pic", "ש.sql"])
        #expect(files.map(\.status) == [.added, .renamed, .deleted, .modified, .modified])
        #expect(files.map(\.isBinary) == [false, false, false, true, false])
        #expect(files.map(\.addedCount) == changes.map(\.addedCount))
        #expect(files.map(\.deletedCount) == changes.map(\.removedCount))
    }

    nonisolated static let texts = [
        "a\n", "  x\n\ty\n\n\nz", "```\nq\n```", "# t\n````", "$$x$$", "    \n", "~~~", "שלום\n\n| a |\n| - |",
        String(repeating: "x", count: 200_000) + "\nend",
    ]

    @Test(arguments: texts) func theCodeViewGetsTheWholeFile(text: String) async throws {
        let model = try await model(["best_candidate": ""], ["entries": [["path": "a/b.py", "type": "file"]], "content": text])
        await model.loadFiles()
        model.open(try #require(model.state.files.value?.files.first))
        for _ in 0..<500 where model.state.opened?.content.isLoading == true { try await Task.sleep(for: .milliseconds(10)) }
        let opened = try #require(model.state.opened)
        #expect(opened.content.value == .text(text))
        let blocks = MarkdownDocument(opened.file.codeBlock(text)).blocks
        #expect(blocks.count == 1)
        guard case .code(let code)? = blocks.first?.content else {
            Issue.record("no code block")
            return
        }
        #expect(code.language == "py")
        #expect(code.text == (text.hasSuffix("\n") ? String(text.dropLast()) : text))
    }

    @Test func theDiffDrawsInASheet() async throws {
        let change = try #require(await changes().last)
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 320, height: 640))
        let host = UIHostingController(rootView: RunDiffView(change: change))
        window.rootViewController = host
        window.isHidden = false
        let limit = CGSize(width: 320, height: CGFloat.greatestFiniteMagnitude)
        let spinner = host.sizeThatFits(in: limit).height
        window.layoutIfNeeded()
        for _ in 0..<100 where host.sizeThatFits(in: limit).height <= spinner {
            try await Task.sleep(for: .milliseconds(20))
        }
        #expect(host.sizeThatFits(in: limit).height > spinner)
    }

    private func changes() async throws -> [RunFileChange] {
        guard case .changes(let changes)? = try await model(["best_candidate": Self.patch]).state.run?.best else { return [] }
        return changes
    }

    /// One answer has the run, the file list and the file: each reader takes its own fields.
    private func model(_ result: [String: Any], _ more: [String: Any] = [:]) async throws -> RunDetailModel {
        var answer: [String: Any] = [
            "optimization_id": "r1", "status": "success", "username": "dana", "blackbox_result": result,
        ]
        answer.merge(more) { $1 }
        let json = String(decoding: try JSONSerialization.data(withJSONObject: answer), as: UTF8.self)
        let model = RunDetailModel(runID: "r1", connection: RunsFixedServer(json: json), me: "dana")
        await model.refresh()
        return model
    }
}
