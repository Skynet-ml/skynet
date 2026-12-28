import PhosphorSwift
import PhotosUI
import SkynetCore
import SkynetUI
import SwiftUI
import UniformTypeIdentifiers

/// What is below the transcript: the cards and messages that need the person, the settings, and the draft.
struct ChatComposerView: View {
    let page: ChatPageStore

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.sm) {
            ChatFittedScroll { ChatComposerCards(page: page) }
            if case .none(let reason) = page.read(\.action), let phrase = reason.phrase {
                SkynetText(phrase.text, style: TypeTokens.caption, color: ColorTokens.text2)
            }
            ChatSetupChips(page: page)
            ChatDraftRow(page: page)
        }
        .padding(.horizontal, SpacingTokens.lg)
        .padding(.vertical, SpacingTokens.sm)
        .background(ColorTokens.background.color)
    }
}

extension ChatPhrase {
    var text: String {
        // A text of the catalog without a value must not go through the format.
        if let argument { Localized.text(key, argument) } else { Localized.text(key) }
    }
}

/// A scroll view that is only as high as its content. It gets lower when the place is small.
struct ChatFittedScroll<Content: View>: View {
    /// Inside another scroll view there is no end of the place, so it must have a limit there.
    var longest: CGFloat?
    @ViewBuilder let content: Content
    @State private var height: CGFloat = 0

    var body: some View {
        ScrollView {
            content
                .frame(maxWidth: .infinity, alignment: .leading)
                .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { height = $0 }
        }
        // The transcript can be too low to pull the keyboard down there.
        .scrollDismissesKeyboard(.interactively)
        .frame(minHeight: longest.map { min(height, $0) }, maxHeight: min(height, longest ?? height))
    }
}

private struct ChatComposerCards: View {
    let page: ChatPageStore

    private var composer: ChatComposer { page.composer }
    private var state: ChatComposer.State { page.input.state }

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.sm) {
            ForEach(state.approvals) { ChatApprovalView(card: $0, composer: composer) }
            if let question = state.question {
                ChatQuestionView(card: question, page: page)
            }
            notice
            ForEach(state.steers) { steer in
                VStack(alignment: .leading, spacing: 0) {
                    SkynetText(steer.text, style: TypeTokens.secondary)
                    SkynetText(
                        Localized.text("mobile.composer.steer.waiting"), style: TypeTokens.caption,
                        color: ColorTokens.text2)
                    SkynetButton(Localized.text("mobile.composer.steer.take_back"), kind: .plain) {
                        Task { await composer.takeBack(steer.id) }
                    }
                    .disabled(steer.isTakingBack)
                }
            }
            ForEach(state.files) { file in
                ChatFileRow(file: file, composer: composer).disabled(state.isSending)
            }
        }
    }

    @ViewBuilder private var notice: some View {
        let notice = page.read(\.shownNotice)
        let again = page.read(\.sendAgainTextKey)
        VStack(spacing: SpacingTokens.sm) {
            if let notice {
                SkynetBanner(notice.phrase.text, kind: .warning, onClose: { composer.dismissNotice() })
            }
            if let again {
                SkynetBanner(
                    Localized.text(again), kind: .warning,
                    actionTitle: Localized.text("mobile.composer.again.action")
                ) {
                    Task { await composer.sendAgain() }
                }
            }
        }
        .onChange(of: again.map { Localized.text($0) } ?? notice?.phrase.text) { _, text in
            if let text { AccessibilityNotification.Announcement(text).post() }
        }
    }
}

private struct ChatFileRow: View {
    let file: ChatDraftFile
    let composer: ChatComposer

    var body: some View {
        HStack(spacing: SpacingTokens.sm) {
            SkynetIcon(file.kind == .image ? .image : .file).foregroundStyle(ColorTokens.text2.color)
            VStack(alignment: .leading, spacing: 0) {
                SkynetText(chatLeftToRight(file.name), style: TypeTokens.secondary)
                if let phrase = file.phrase {
                    SkynetText(phrase.text, style: TypeTokens.caption, color: ColorTokens.text2)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .accessibilityElement(children: .combine)
            if file.canRetry {
                SkynetButton(icon: .arrowClockwise, label: "\(Localized.text("mobile.common.retry")), \(file.name)") {
                    composer.retryUpload(file.id)
                }
            }
            SkynetButton(icon: .x, label: "\(Localized.text("mobile.composer.file.remove")), \(file.name)") {
                composer.removeFile(file.id)
            }
        }
    }
}

/// The text field with its buttons.
private struct ChatDraftRow: View {
    let page: ChatPageStore
    @State private var picksPhotos = false
    @State private var picksFiles = false
    @State private var photos: [PhotosPickerItem] = []

    private var composer: ChatComposer { page.composer }
    private var state: ChatComposer.State { page.input.state }

    var body: some View {
        HStack(alignment: .bottom, spacing: SpacingTokens.sm) {
            attach
            TextField(
                text: Binding(get: { state.text }, set: { composer.setText($0) }), prompt: placeholder, axis: .vertical
            ) {
                placeholder
            }
            .skynetFont(TypeTokens.body)
            .foregroundStyle(ColorTokens.text1.color)
            .lineLimit(1...6)
            .padding(.horizontal, SpacingTokens.md)
            .padding(.vertical, SpacingTokens.sm)
            .frame(minHeight: TouchTarget.minimum)
            .overlay(RoundedRectangle(cornerRadius: RadiusTokens.xl).stroke(ColorTokens.border.color))
            .accessibilityIdentifier("chat-draft")
            buttons
        }
        .photosPicker(
            isPresented: $picksPhotos, selection: $photos, maxSelectionCount: room, matching: .images,
            preferredItemEncoding: .current
        )
        .onChange(of: photos) { _, items in
            guard !items.isEmpty else { return }
            photos = []
            Task { await page.addPhotos(items) }
        }
        .fileImporter(isPresented: $picksFiles, allowedContentTypes: [.data], allowsMultipleSelection: true) { result in
            guard case .success(let urls) = result else { return }
            Task { await composer.addFiles(urls) }
        }
        .closesForNewScreen($picksPhotos)
        .closesForNewScreen($picksFiles)
    }

    private var placeholder: Text { Text(verbatim: Localized.text("mobile.composer.placeholder")) }
    private var room: Int { max(1, ChatFileLimit.filesPerMessage - state.files.count) }

    private var attach: some View {
        Menu {
            Button {
                picksPhotos = true
            } label: {
                Text(verbatim: Localized.text("mobile.composer.attach.photos"))
            }
            Button {
                picksFiles = true
            } label: {
                Text(verbatim: Localized.text("mobile.composer.attach.files"))
            }
        } label: {
            SkynetIcon(.plus, label: Localized.text("mobile.composer.attach"))
                .foregroundStyle(ColorTokens.text2.color)
                .frame(minWidth: TouchTarget.minimum, minHeight: TouchTarget.minimum)
        }
    }

    @ViewBuilder private var buttons: some View {
        let action = page.read(\.action)
        // With a text in the field, the main button sends it, so a running turn needs its own stop.
        if action != .stop, page.read(\.canStop) {
            SkynetButton(icon: .stop, label: Localized.text("mobile.composer.stop"), kind: .secondary) {
                Task { await composer.stopTurn() }
            }
        }
        if action == .busy {
            ProgressView()
                .frame(minWidth: TouchTarget.minimum, minHeight: TouchTarget.minimum)
                .accessibilityLabel(Localized.text(action.textKey))
        } else {
            SkynetButton(icon: action.icon, label: Localized.text(action.textKey), kind: .primary) { tap(action) }
                .disabled(action.isNone)
                .accessibilityIdentifier("chat-send")
        }
    }

    private func tap(_ shown: ChatComposer.Action) {
        // The person tapped what the button showed. It can mean another thing now.
        guard composer.action == shown else { return }
        if shown == .send { page.chat.showEnd() }
        Task { await composer.tap() }
    }
}

extension ChatComposer.Action {
    fileprivate var isNone: Bool { if case .none = self { true } else { false } }

    fileprivate var icon: Ph {
        switch self {
        case .send, .busy, .none: .arrowUp
        case .steer: .arrowBendDownRight
        case .stop: .stop
        }
    }
}
