#if canImport(SwiftUI) && canImport(UIKit)
import SkynetCore
import SwiftUI

/// A request that waits. The buttons are below the complete command, so a person passes all of it.
struct ComputerApprovalCard<Transcript: Sendable>: View {
    let model: ComputerChatModel<Transcript>
    let approval: ComputerChatApproval

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(LocalizedStringKey(approval.kind.textKey)).font(.headline).accessibilityAddTraits(.isHeader)
            if let subagent = approval.subagent {
                LabeledContent("mobile.computer_chat.approval.subagent") {
                    Text(verbatim: ComputerText.name(subagent))
                }
            }
            LabeledContent("mobile.computer_chat.approval.computer") {
                Text(verbatim: ComputerText.name(model.computer.name))
            }
            LabeledContent("mobile.computer_chat.approval.folder") {
                Text(verbatim: ComputerText.path(model.folderName(approval)))
                    .environment(\.layoutDirection, .leftToRight)
            }
            if let name = model.otherFolderName(approval) {
                LabeledContent("mobile.computer_chat.approval.request_folder") {
                    Text(verbatim: ComputerText.path(name)).environment(\.layoutDirection, .leftToRight)
                }
            }
            LabeledContent("mobile.computer_chat.approval.tool") {
                Text(verbatim: ComputerText.path(approval.tool)).environment(\.layoutDirection, .leftToRight)
            }
            // The approval covers each of these texts, so the person must see all of them.
            if approval.shownCommand != nil {
                ForEach(Array(approval.explanations.enumerated()), id: \.offset) { _, text in
                    Text(verbatim: ComputerText.sentence(text)).fixedSize(horizontal: false, vertical: true)
                }
                if !approval.choices.isEmpty {
                    LabeledContent("mobile.computer_chat.approval.choices") {
                        VStack(alignment: .trailing) {
                            ForEach(Array(approval.choices.enumerated()), id: \.offset) { _, choice in
                                Text(verbatim: ComputerText.name(choice))
                            }
                        }
                    }
                }
            }
            command
            HStack {
                Button("mobile.computer_chat.approval.deny", role: .destructive) {
                    Task { await model.deny(approval) }
                }
                .buttonStyle(.bordered)
                .disabled(!model.canStop || isAnswered)
                if approval.shownCommand != nil {
                    Button("mobile.computer_chat.approval.approve") { Task { await model.approve(approval) } }
                        .buttonStyle(.borderedProminent)
                        .disabled(model.obstacle != nil || model.isWorking || isAnswered)
                }
                if isAnswered { ProgressView() }
            }
            .controlSize(.large)
            if !isAnswered {
                ForEach(model.panels.visible) { model.panels.entry($0)?.accessory(for: approval) }
            }
        }
        .computerCard()
    }

    @ViewBuilder private var command: some View {
        if let shown = approval.shownCommand {
            Text(verbatim: shown)
                .font(.body.monospaced())
                .multilineTextAlignment(.leading)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
                .environment(\.layoutDirection, .leftToRight)
                .padding(8)
                .background(.quaternary, in: .rect(cornerRadius: 8))
            if approval.hasHiddenCharacters {
                Label("mobile.computer_chat.approval.hidden_characters", systemImage: "exclamationmark.triangle")
                    .foregroundStyle(.orange)
            }
        } else {
            Label("mobile.computer_chat.approval.too_large", systemImage: "desktopcomputer")
        }
    }

    private var isAnswered: Bool { model.answeredHere.contains(approval.id) }
}

extension View {
    func computerCard() -> some View {
        frame(maxWidth: .infinity, alignment: .leading)
            .padding()
            .background(.background.secondary, in: .rect(cornerRadius: 16))
    }
}
#endif
