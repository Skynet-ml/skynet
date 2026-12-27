#if canImport(SwiftUI) && canImport(UIKit)
import SwiftUI

/// The lines of a file with their numbers, always left to right. The code and Markdown blocks of SkynetUI
/// replace it (SKY-1743).
struct ComputerFileText: View {
    let code: ComputerFileCode

    var body: some View {
        ScrollViewReader { reader in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0) {
                    ForEach(code.lines.indices, id: \.self) { index in
                        HStack(alignment: .top) {
                            Text(verbatim: String(index + 1)).foregroundStyle(.secondary).accessibilityHidden(true)
                            Text(verbatim: ComputerText.path(code.lines[index].replacing("\t", with: "    ")))
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .textSelection(.enabled)
                        }
                        .background(index + 1 == code.shownLine ? Color.yellow.opacity(0.3) : Color.clear)
                    }
                }
                .padding(.horizontal)
            }
            .onAppear {
                if let line = code.shownLine { reader.scrollTo(line - 1, anchor: .center) }
            }
        }
        .font(.footnote.monospaced())
        .multilineTextAlignment(.leading)
        .environment(\.layoutDirection, .leftToRight)
    }
}
#endif
