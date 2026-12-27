#if canImport(SwiftUI)
import SwiftUI

/// The lines of a unified diff, always left to right. The diff block of SkynetUI replaces it (SKY-1743).
struct ComputerDiffText: View {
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
