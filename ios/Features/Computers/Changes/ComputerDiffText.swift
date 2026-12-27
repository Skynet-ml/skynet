#if canImport(SwiftUI)
import SwiftUI

/// The lines of a unified diff, always left to right. The diff block of SkynetUI replaces it (SKY-1743).
struct ComputerDiffText: View {
    private let lines: [String]

    init(text: String) { lines = ComputerFileDiff.lines(of: text) }

    var body: some View {
        LazyVStack(alignment: .leading, spacing: 0) {
            ForEach(lines.indices, id: \.self) { index in
                Text(verbatim: ComputerText.path(lines[index]))
                    .foregroundStyle(color(lines[index]))
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .font(.footnote.monospaced())
        .multilineTextAlignment(.leading)
        .environment(\.layoutDirection, .leftToRight)
        .textSelection(.enabled)
    }

    private func color(_ line: String) -> Color {
        switch line.first {
        case "+": .green
        case "-": .red
        case "@": .secondary
        default: .primary
        }
    }
}
#endif
