#if canImport(SwiftUI) && canImport(UIKit)
import SkynetCore
import SkynetUI
import SwiftUI
import UIKit

struct AddComputerView: View {
    let model: AddComputerModel
    @State private var code = ""
    @Environment(\.dismiss) private var dismiss
    @Environment(\.openURL) private var openURL

    var body: some View {
        NavigationStack {
            // A form scrolls, so the largest text size cuts nothing.
            Form { content }
                .navigationTitle("mobile.computers.add")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("mobile.computers.close") { dismiss() }
                    }
                }
        }
        .onDisappear { model.cancel() }
    }

    @ViewBuilder private var content: some View {
        switch model.step {
        case .explain:
            Section {
                Text("mobile.computers.add.where")
                Text("mobile.computers.help").foregroundStyle(.secondary)
            }
            startButtons
        case .scan:
            Section {
                QRScannerView { code in Task { await model.submit(code) } }
                    .frame(height: 320)
                    .listRowInsets(EdgeInsets())
                    .accessibilityLabel(Text("mobile.computers.scan.label"))
            } footer: {
                Text("mobile.computers.scan.text")
            }
            Button("mobile.computers.type_code") { model.typeCode() }
        case .typeCode(let cameraRefused):
            if cameraRefused {
                Section {
                    Text("mobile.computers.camera_refused")
                    Button("mobile.computers.open_settings") {
                        if let url = URL(string: UIApplication.openSettingsURLString) { openURL(url) }
                    }
                }
            }
            Section {
                TextField("mobile.computers.code", text: $code)
                    .font(.body.monospaced())
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .multilineTextAlignment(.leading)
                    .environment(\.layoutDirection, .leftToRight)
                    .onSubmit { submit() }
                Button("mobile.computers.pair") { submit() }.disabled(code.isEmpty)
            } footer: {
                Text("mobile.computers.code.text")
            }
        case .connecting:
            ProgressView("mobile.computers.connecting")
        case .compare(let offer):
            Section {
                Text(verbatim: offer.computerName).font(.headline)
                Text(verbatim: offer.digits)
                    .font(.largeTitle.monospacedDigit().bold())
                    .frame(maxWidth: .infinity)
                    .environment(\.layoutDirection, .leftToRight)
                    .speechSpellsOutCharacters()
                Text("mobile.computers.compare.text")
                if offer.needsConfirmation {
                    Text("mobile.computers.compare.question")
                    Button("mobile.computers.compare.same") { model.confirm(true) }
                    Button("mobile.computers.compare.different", role: .destructive) { model.confirm(false) }
                } else {
                    ProgressView("mobile.computers.compare.waiting")
                }
            }
        case .paired(let computer):
            Section {
                Text(Localized.text("mobile.computers.paired", computer.name))
                Button("mobile.computers.done") { dismiss() }
            }
        case .failed(let failure):
            Section { Text(Localized.text(failure.textKey)) }
            startButtons
        }
    }

    private var startButtons: some View {
        Section {
            Button("mobile.computers.scan") { Task { await model.scan() } }
            Button("mobile.computers.type_code") { model.typeCode() }
        }
    }

    private func submit() {
        Task { await model.submit(code) }
    }
}
#endif
