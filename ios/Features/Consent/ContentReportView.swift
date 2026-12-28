#if canImport(UIKit)
import SkynetCore
import SkynetUI
import SwiftUI

/// Sends a report about one cloud answer.
private struct ContentReportView: View {
    @State var model: ContentReportModel
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: SpacingTokens.lg) {
                StepHeader(title: Localized.text("mobile.report.title"), text: Localized.text("mobile.report.intro"))
                if model.isSent {
                    SkynetBanner(Localized.text("mobile.report.sent"), kind: .success)
                } else {
                    form
                }
                SkynetButton(
                    Localized.text(model.isSent ? "mobile.common.close" : "mobile.common.cancel"), kind: .plain
                ) { dismiss() }
            }
            .padding(SpacingTokens.lg)
        }
        .scrollDismissesKeyboard(.interactively)
        .disabled(model.isSending)
        .overlay { if model.isSending { WorkingIndicator() } }
        .background(ColorTokens.background.color)
        .interactiveDismissDisabled(model.isSending)
    }

    @ViewBuilder private var form: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.xs) {
            ForEach(ContentReportReason.allCases) { reason in
                Button { model.reason = reason } label: {
                    HStack(spacing: SpacingTokens.md) {
                        SkynetIcon(model.reason == reason ? .checkCircle : .circle)
                        SkynetText(Localized.text(reason.textKey))
                    }
                    .frame(maxWidth: .infinity, minHeight: TouchTarget.minimum, alignment: .leading)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityAddTraits(model.reason == reason ? .isSelected : [])
            }
        }
        VStack(alignment: .leading, spacing: SpacingTokens.xs) {
            SkynetText(Localized.text("mobile.report.note"), style: TypeTokens.label)
            TextField("", text: $model.note, axis: .vertical)
                .skynetFont(TypeTokens.body)
                .foregroundStyle(ColorTokens.text1.color)
                .lineLimit(3...8)
                .padding(SpacingTokens.md)
                .background(ColorTokens.muted.color, in: RoundedRectangle(cornerRadius: RadiusTokens.md))
                .accessibilityLabel(Localized.text("mobile.report.note"))
        }
        if let key = model.failureKey { StepFailure(textKey: key) }
        SkynetButton(Localized.text("mobile.report.send")) { Task { await model.send() } }
            .disabled(!model.canSend)
            .accessibilityIdentifier("send-report")
    }
}

/// The entry of a long press menu on a cloud answer. An answer without a stored id has no entry.
struct ContentReportMenuItem: View {
    let messageID: Int?
    @Binding var target: ContentReportTarget?

    var body: some View {
        if let messageID {
            Button { target = ContentReportTarget(messageID: messageID) } label: {
                Label(Localized.text("mobile.report.action"), systemImage: "flag")
            }
        }
    }
}

extension View {
    /// Shows the report sheet for the answer in `target`. Put it once on the chat screen.
    func contentReportSheet(_ target: Binding<ContentReportTarget?>, client: SignedInClient) -> some View {
        sheet(item: target) { ContentReportView(model: ContentReportModel(target: $0, client: client)) }
            .closesForNewScreen(
                Binding(get: { target.wrappedValue != nil }, set: { if !$0 { target.wrappedValue = nil } }))
    }
}
#endif
