#if canImport(SwiftUI) && canImport(UIKit)
import SwiftUI

/// One terminal on the full screen.
struct ComputerTerminalView: View {
    let terminals: ComputerTerminals
    let terminal: ComputerTerminal

    @State private var isClosing = false
    @Environment(\.openURL) private var openURL
    @Environment(\.scenePhase) private var scenePhase

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                notices
                // A terminal is left to right in each language.
                ComputerTerminalContent(terminal: terminal)
                    .grayscale(isOld ? 1 : 0)
                    .opacity(isOld ? 0.5 : 1)
                    .overlay { if let lock = terminal.lock { lockCover(lock) } }
                    .environment(\.layoutDirection, .leftToRight)
                if !terminal.isEnded { ComputerTerminalKeyRow(terminal: terminal) }
            }
            .navigationTitle(Text(verbatim: ComputerText.name(terminal.folderName)))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("mobile.computers.close", action: close).disabled(terminal.isEnding)
                }
            }
        }
        .coveredInAppSwitcher()
        // An alert is above the cover, and the address in it can hold a secret.
        .onChange(of: scenePhase) { _, phase in if phase != .active { terminal.closeLink() } }
        .onReceive(
            NotificationCenter.default.publisher(for: UIApplication.protectedDataWillBecomeUnavailableNotification)
        ) { _ in terminals.phoneLocked() }
        .confirmationDialog(
            "mobile.computer_terminal.close_question", isPresented: $isClosing, titleVisibility: .visible
        ) {
            Button("mobile.computer_terminal.end", role: .destructive) { Task { await terminals.endCurrent() } }
            Button("mobile.computer_terminal.keep_running") { Task { await terminals.leaveCurrent() } }
            Button("mobile.computers.cancel", role: .cancel) {}
        } message: {
            Text("mobile.computer_terminal.close_text")
        }
        .sheet(
            isPresented: Binding(get: { terminal.pasteQuestion != nil }, set: { if !$0 { terminal.cancelPaste() } })
        ) { ComputerTerminalPasteSheet(terminal: terminal) }
        .alert(
            "mobile.computer_terminal.link_question",
            isPresented: Binding(get: { terminal.linkQuestion != nil }, set: { if !$0 { terminal.closeLink() } }),
            presenting: terminal.linkQuestion
        ) { link in
            Button("mobile.computer_terminal.open_link") { openURL(link) }
            Button("mobile.computers.cancel", role: .cancel) {}
        } message: { link in
            Text(verbatim: ComputerText.command(link.absoluteString))
        }
    }

    private var isOld: Bool { terminal.state != .running }

    private func close() {
        if terminal.info == nil && !terminal.isOpening || terminal.isEnded {
            Task { await terminals.leaveCurrent() }
        } else {
            isClosing = true
        }
    }

    @ViewBuilder private var notices: some View {
        switch terminal.state {
        case .closed, .running: EmptyView()
        case .connecting: ComputerTerminalNotice(textKey: "mobile.computer_terminal.connecting")
        case .reconnecting: ComputerTerminalNotice(textKey: "mobile.computer_terminal.reconnecting")
        case .ended(let reason): ComputerTerminalNotice(textKey: reason.textKey)
        case .failed(let problem):
            ComputerTerminalNotice(
                textKey: problem.textKey, buttonKey: terminal.canOpen ? "mobile.computers.try_again" : nil,
                action: { Task { await terminal.open() } })
        }
        if terminal.isOutputSkipped {
            ComputerTerminalNotice(
                textKey: "mobile.computer_terminal.output_skipped", buttonKey: "mobile.computer_terminal.hide",
                action: terminal.hideSkipped)
        }
        if let notice = terminal.notice {
            ComputerTerminalNotice(
                textKey: notice.textKey, buttonKey: "mobile.computer_terminal.hide", action: terminal.hideNotice)
        }
    }

    private func lockCover(_ lock: ComputerTerminal.Lock) -> some View {
        VStack(spacing: 16) {
            Text(LocalizedStringKey(lock.textKey)).multilineTextAlignment(.center)
            Button("mobile.computers.locked.unlock") { Task { await terminal.open() } }
                .buttonStyle(.borderedProminent)
                .disabled(!terminal.canOpen)
        }
        .padding()
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(.background)
    }
}

/// The view of the library, or nothing when the app has another screen, such as in a preview.
private struct ComputerTerminalContent: View {
    let terminal: ComputerTerminal

    var body: some View {
        #if canImport(SwiftTerm)
        if let screen = terminal.screen as? ComputerTerminalLibraryScreen {
            ComputerTerminalLibraryContent(screen: screen, fontSize: terminal.fontSize, isLocked: terminal.lock != nil)
                .accessibilityHidden(terminal.lock != nil)
        }
        #endif
    }
}

private struct ComputerTerminalNotice: View {
    let textKey: String
    var buttonKey: String?
    var action: (() -> Void)?

    var body: some View {
        HStack {
            Text(LocalizedStringKey(textKey)).font(.footnote).frame(maxWidth: .infinity, alignment: .leading)
            if let buttonKey, let action { Button(LocalizedStringKey(buttonKey), action: action).font(.footnote) }
        }
        .padding(.horizontal)
        .padding(.vertical, 8)
        .background(.thinMaterial)
    }
}

private struct ComputerTerminalKeyRow: View {
    let terminal: ComputerTerminal

    var body: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 6) {
                ForEach(ComputerTerminalKey.allCases, id: \.self, content: button)
                // The system button reads the clipboard without a second question of iOS.
                PasteButton(payloadType: String.self) { texts in
                    if let text = texts.first { terminal.paste(text) }
                }
                .labelStyle(.iconOnly)
            }
            .padding(.horizontal, 8)
        }
        .frame(minHeight: 44)
        .disabled(!terminal.canType)
        .environment(\.layoutDirection, .leftToRight)
    }

    private func button(_ key: ComputerTerminalKey) -> some View {
        let isOn = key == .control && terminal.isControlOn
        return Button { terminal.press(key) } label: {
            Text(verbatim: key.label).font(.body.monospaced()).frame(minWidth: 32, minHeight: 32)
        }
        .buttonStyle(.bordered)
        .tint(isOn ? .accentColor : .secondary)
        .accessibilityLabel(key.nameKey.map { Text(LocalizedStringKey($0)) } ?? Text(verbatim: key.label))
        .accessibilityAddTraits(isOn ? .isSelected : [])
    }
}

private struct ComputerTerminalPasteSheet: View {
    let terminal: ComputerTerminal

    var body: some View {
        NavigationStack {
            ScrollView {
                if let paste = terminal.pasteQuestion {
                    VStack(alignment: .leading, spacing: 12) {
                        if paste.hasControls { Text("mobile.computer_terminal.paste_controls").font(.footnote) }
                        Text(verbatim: paste.shownText)
                            .font(.body.monospaced())
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .environment(\.layoutDirection, .leftToRight)
                    }
                    .padding()
                }
            }
            .navigationTitle("mobile.computer_terminal.paste_question")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("mobile.computers.cancel", action: terminal.cancelPaste)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("mobile.computer_terminal.paste", action: terminal.confirmPaste)
                }
            }
        }
        .coveredInAppSwitcher()
    }
}

/// Hides the content in the picture that iOS takes for the app switcher.
private struct AppSwitcherCover: ViewModifier {
    @Environment(\.scenePhase) private var scenePhase

    func body(content: Content) -> some View {
        content.overlay {
            if scenePhase != .active { Rectangle().fill(.background).ignoresSafeArea() }
        }
    }
}

private extension View {
    func coveredInAppSwitcher() -> some View { modifier(AppSwitcherCover()) }
}
#endif
