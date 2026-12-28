#if canImport(SwiftUI) && canImport(UIKit)
import SkynetCore
import SkynetUI
import SwiftUI
import UIKit

/// The route in the row of a computer.
struct ComputerRouteLabel: View {
    let model: ComputerConnectionModel

    var body: some View {
        if let key = model.routeKey {
            Text(Localized.text(key)).font(.subheadline).foregroundStyle(.secondary)
        }
    }
}

/// The connection details of a computer. Put it in a `List` or a `Form`. The owner of the model
/// calls `run`.
struct ComputerConnectionSection: View {
    let model: ComputerConnectionModel
    @Environment(\.openURL) private var openURL

    var body: some View {
        Section {
            if let key = model.routeKey {
                LabeledContent("mobile.computer_connection.route", value: Localized.text(key))
            }
            Toggle(
                "mobile.computer_connection.direct",
                isOn: Binding(get: { model.isDirectOn }, set: { model.setDirect($0) }))
            if model.needsExplanation {
                Text("mobile.computer_connection.local_network")
                Button("mobile.computer_connection.continue") { model.continueToLocalNetwork() }
            }
            if let key = model.errorKey {
                Text(Localized.text(key)).foregroundStyle(.secondary)
            }
            if model.showsOpenSettings {
                Button("mobile.computers.open_settings") {
                    if let url = URL(string: UIApplication.openSettingsURLString) { openURL(url) }
                }
            }
        } header: {
            Text("mobile.computer_connection.title")
        } footer: {
            Text("mobile.computer_connection.direct.text")
        }
    }
}
#endif
