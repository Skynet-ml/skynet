import CoreTransferable
import SkynetUI
import SwiftUI
import UniformTypeIdentifiers

/// Loads the data of the account, then gives it to the share sheet.
struct AccountExportView: View {
    @State var model: AccountExportModel
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: SpacingTokens.lg) {
                StepHeader(
                    title: Localized.text("mobile.account.export"), text: Localized.text("mobile.account.export_text"))
                if let failure = model.failure {
                    StepFailure(textKey: failure.textKey)
                    SkynetButton(Localized.text("mobile.common.retry")) { Task { await model.load() } }
                } else if let file = model.file {
                    ShareLink(item: ExportFile(data: file), preview: SharePreview(ExportFile.name)) {
                        Text(verbatim: Localized.text("mobile.account.export_share"))
                            .skynetFont(TypeTokens.label)
                            .frame(minHeight: TouchTarget.minimum)
                    }
                    .buttonStyle(.borderedProminent)
                } else {
                    WorkingIndicator().frame(maxWidth: .infinity)
                }
                SkynetButton(Localized.text("mobile.common.close"), kind: .plain) { dismiss() }
            }
            .padding(SpacingTokens.lg)
        }
        .background(ColorTokens.background.color)
        .task { await model.load() }
    }
}

/// The export in memory. The app that receives it decides where it is saved.
private struct ExportFile: Transferable {
    static let name = "skynet-export.json"
    let data: Data

    static var transferRepresentation: some TransferRepresentation {
        DataRepresentation(exportedContentType: .json) { (file: ExportFile) in file.data }
            .suggestedFileName(name)
    }
}
