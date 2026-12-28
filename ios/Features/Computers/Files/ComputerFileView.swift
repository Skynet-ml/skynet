#if canImport(SwiftUI) && canImport(UIKit)
import SkynetUI
import SwiftUI
import UIKit

/// The text of a file for the code block.
struct ComputerFileCode: Equatable, Sendable {
    let lines: [String]
    /// The ending of the file name, for the colors.
    let language: String
    /// The line to scroll to and to mark. The first line is 1.
    let shownLine: Int?
}

/// The blocks of SkynetUI that the file view needs.
struct ComputerFileBlocks {
    /// Shows line numbers and colors, always from left to right. The person can select and copy the text.
    let code: (ComputerFileCode) -> AnyView
    /// Loads no picture. The person can select and copy the text.
    let markdown: (String) -> AnyView
}

struct ComputerFileView: View {
    let model: ComputerFilesModel
    let blocks: ComputerFileBlocks

    var body: some View {
        if let file = model.file {
            VStack(alignment: .leading, spacing: 0) {
                notes(file)
                switch file.phase {
                case .loading:
                    ProgressView("mobile.computer_files.loading")
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                case .failed(let failure):
                    ContentUnavailableView {
                        Label(LocalizedStringKey(failure.textKey), systemImage: failure.symbol)
                    } actions: {
                        Button(LocalizedStringKey(failure.tryAgainKey)) { Task { await model.tryFileAgain() } }
                    }
                case .ready(let content):
                    show(content, of: file)
                }
            }
            .navigationTitle(Text(verbatim: ComputerText.path(file.name)))
            .toolbar {
                if file.isMarkdown, case .ready(.text) = file.phase {
                    Button {
                        model.showMarkdown(!file.showsMarkdown)
                    } label: {
                        Text(LocalizedStringKey(
                            file.showsMarkdown ? "mobile.computer_files.source" : "mobile.computer_files.formatted"))
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func notes(_ file: ComputerFilesModel.OpenFile) -> some View {
        Group {
            if case .ready(.text(_, isCut: true)) = file.phase { Text("mobile.computer_files.cut") }
            if file.isLineMissing { Text("mobile.computer_files.line_missing") }
        }
        .font(.footnote)
        .padding(.horizontal)
    }

    @ViewBuilder
    private func show(_ content: ComputerFileContent, of file: ComputerFilesModel.OpenFile) -> some View {
        switch content {
        case .text(let lines, _) where lines.isEmpty:
            ContentUnavailableView("mobile.computer_files.empty", systemImage: "doc")
        case .text(let lines, _) where file.isMarkdown && file.showsMarkdown:
            blocks.markdown(lines.joined(separator: "\n"))
        case .text(let lines, _):
            blocks.code(ComputerFileCode(
                lines: lines, language: (file.name as NSString).pathExtension.lowercased(), shownLine: file.shownLine))
        case .picture(let data):
            if let image = UIImage(data: data) {
                Image(uiImage: image).resizable().scaledToFit()
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .accessibilityLabel(Text(verbatim: ComputerText.path(file.name)))
            } else {
                size(of: file, note: "mobile.computer_files.binary")
            }
        case .pictureTooLarge:
            size(of: file, note: "mobile.computer_files.picture_too_large")
        case .binary:
            size(of: file, note: "mobile.computer_files.binary")
        }
    }

    private func size(of file: ComputerFilesModel.OpenFile, note: LocalizedStringKey) -> some View {
        ContentUnavailableView {
            Label { Text(verbatim: ComputerText.path(file.name)) } icon: { Image(systemName: "doc") }
        } description: {
            Text(note)
            Text(verbatim: Int64(file.size).formatted(.byteCount(style: .file).locale(Localized.locale)))
        }
    }
}

extension ComputerFileFailure {
    fileprivate var symbol: String {
        if case .locked = self { "lock" } else { "doc" }
    }
}
#endif
