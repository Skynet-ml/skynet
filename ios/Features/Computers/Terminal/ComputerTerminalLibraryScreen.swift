#if canImport(SwiftTerm) && canImport(UIKit)
import SwiftTerm
import SwiftUI
import UIKit

/// The view of the library, without the actions that would go past `ComputerTerminal`.
final class ComputerTerminalLibraryView: TerminalView {
    weak var model: ComputerTerminal?

    /// The menu and Command-V of a keyboard come here. The library would send the text at once.
    override func paste(_ sender: Any?) {
        if let text = UIPasteboard.general.string { model?.paste(text) }
    }

    /// The core of the library sends its answers, focus reports and taps here. The keys do not pass here:
    /// they go to `terminalDelegate` at once.
    override func send(source: Terminal, data: ArraySlice<UInt8>) { model?.reported(Array(data)) }

    /// The library stops the repeat of a held key only in `pressesEnded`. iOS cancels a press when the app
    /// is not active, and the key would then repeat with nobody at the keyboard.
    override func pressesCancelled(_ presses: Set<UIPress>, with event: UIPressesEvent?) {
        pressesEnded(presses, with: event)
    }

    @objc func pinched(_ pinch: UIPinchGestureRecognizer) {
        guard pinch.state == .changed else { return }
        model?.zoom(by: pinch.scale)
        pinch.scale = 1
    }
}

/// Connects the library to `ComputerTerminal`. Here is no logic, because Linux cannot test it.
@MainActor
final class ComputerTerminalLibraryScreen: ComputerTerminalScreen {
    let view = ComputerTerminalLibraryView(frame: .zero)

    weak var terminal: ComputerTerminal? { didSet { view.model = terminal } }

    init() {
        view.terminalDelegate = self
        // The app has its own key row.
        view.inputAccessoryView = nil
        view.semanticContentAttribute = .forceLeftToRight
        view.addGestureRecognizer(
            UIPinchGestureRecognizer(target: view, action: #selector(ComputerTerminalLibraryView.pinched)))
    }

    var usesApplicationCursor: Bool { view.getTerminal().applicationCursor }
    var usesBracketedPaste: Bool { view.getTerminal().bracketedPasteMode }

    func reset() {
        view.getTerminal().resetToInitialState()
        // The library keeps a hidden cursor hidden after a reset.
        view.feed(text: "\u{1B}[?25h")
    }

    func show(_ bytes: [UInt8]) { view.feed(byteArray: bytes[...]) }
}

extension ComputerTerminalLibraryScreen: @preconcurrency TerminalViewDelegate {
    /// Only keys come here. See `ComputerTerminalLibraryView.send`.
    func send(source: TerminalView, data: ArraySlice<UInt8>) { terminal?.typed(Array(data)) }

    func sizeChanged(source: TerminalView, newCols: Int, newRows: Int) {
        terminal?.sizeChanged(ComputerTerminalSize(columns: newCols, rows: newRows))
    }

    /// The library calls this only after a tap of the person.
    func requestOpenLink(source: TerminalView, link: String, params: [String: String]) { terminal?.tappedLink(link) }

    /// OSC 52 from a program. Nothing goes to the clipboard.
    func clipboardCopy(source: TerminalView, content: Data) { terminal?.programTriedToCopy() }

    /// OSC 52 from a program that wants to read the clipboard. `nil` refuses it.
    func clipboardRead(source: TerminalView) -> Data? { nil }

    /// Other commands of iTerm, such as a file or an attention request.
    func iTermContent(source: TerminalView, content: ArraySlice<UInt8>) {}

    /// The library would vibrate, also for old output.
    func bell(source: TerminalView) {}

    func setTerminalTitle(source: TerminalView, title: String) {}
    func hostCurrentDirectoryUpdate(source: TerminalView, directory: String?) {}
    func scrolled(source: TerminalView, position: Double) {}
    func rangeChanged(source: TerminalView, startY: Int, endY: Int) {}
}

struct ComputerTerminalLibraryContent: UIViewRepresentable {
    let screen: ComputerTerminalLibraryScreen
    let fontSize: Double
    let isLocked: Bool

    func makeUIView(context: Context) -> ComputerTerminalLibraryView { screen.view }

    func updateUIView(_ view: ComputerTerminalLibraryView, context: Context) {
        // Each new font makes a new size of the terminal, so small steps of a pinch do nothing.
        let size = (fontSize * 2).rounded() / 2
        if view.font.pointSize != size { view.font = .monospacedSystemFont(ofSize: size, weight: .regular) }
        if isLocked { _ = view.resignFirstResponder() }
    }

    /// The display timer of the library keeps the view alive until this call.
    static func dismantleUIView(_ view: ComputerTerminalLibraryView, coordinator: ()) { view.updateUiClosed() }
}
#endif
