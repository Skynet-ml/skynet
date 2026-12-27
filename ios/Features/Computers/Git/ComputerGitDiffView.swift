#if canImport(SwiftUI)
import SwiftUI

/// The uncommitted changes of one file. It is read-only.
struct ComputerGitDiffView: View {
    let git: ComputerGit
    let path: String
    let openFile: ((String) -> Void)?

    private var isDeleted: Bool { git.status?.files.first { $0.path == path }?.change == .deleted }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading) {
                ComputerGitCodeText(path)
                if let openFile, !isDeleted {
                    Button("mobile.computer_git.open_file", systemImage: "doc.text") { openFile(path) }
                        .frame(minHeight: 44)
                }
                if let problem = git.openDiff?.problem {
                    ComputerGitTryAgainRow(problem: problem) { await git.showDiff(of: path) }
                } else if let diff = git.openDiff?.diff {
                    if diff.text.isEmpty {
                        Text("mobile.computer_git.no_diff").foregroundStyle(.secondary)
                    } else {
                        ComputerGitDiffText(text: diff.text)
                    }
                    if diff.isCut {
                        Text("mobile.computer_git.diff_cut").font(.footnote).foregroundStyle(.secondary)
                    }
                } else {
                    ProgressView().frame(maxWidth: .infinity)
                }
            }
            .padding()
        }
        .task(id: path) { await git.showDiff(of: path) }
        .onDisappear { git.closeDiff() }
    }
}

/// The lines of a unified diff, always left to right. The diff block of SkynetUI replaces it (SKY-1743).
private struct ComputerGitDiffText: View {
    private let lines: [Substring]

    init(text: String) { lines = text.split(separator: "\n", omittingEmptySubsequences: false) }

    var body: some View {
        LazyVStack(alignment: .leading, spacing: 0) {
            ForEach(lines.indices, id: \.self) { index in
                Text(verbatim: ComputerText.path(String(lines[index].replacing("\t", with: "    "))))
                    .foregroundStyle(color(lines[index]))
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .font(.footnote.monospaced())
        .multilineTextAlignment(.leading)
        .environment(\.layoutDirection, .leftToRight)
        .textSelection(.enabled)
    }

    private func color(_ line: Substring) -> Color {
        switch line.first {
        case "+": .green
        case "-": .red
        case "@": .secondary
        default: .primary
        }
    }
}
#endif
