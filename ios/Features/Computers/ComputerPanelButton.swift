#if canImport(SwiftUI)
import SwiftUI

/// What a panel shows before its own issue fills it.
struct ComputerEmptyPanel: View {
    var body: some View {
        ContentUnavailableView("mobile.computer_chat.panel.empty", systemImage: "tray")
    }
}

/// The menu with the panels that the computer supports and allows.
struct ComputerPanelButton: View {
    @Bindable var panels: ComputerPanels

    var body: some View {
        if !panels.visible.isEmpty {
            Menu {
                ForEach(panels.visible) { panel in
                    let badge = panels.entry(panel)?.badge ?? 0
                    Button { panels.open(panel) } label: {
                        Text(LocalizedStringKey(panel.textKey))
                        if badge > 0 { Text(badge, format: .number) }
                    }
                }
            } label: {
                Label("mobile.computer_chat.panels", systemImage: "square.grid.2x2")
            }
            .overlay(alignment: .topTrailing) {
                if panels.badge > 0 {
                    Text(panels.badge, format: .number)
                        .font(.caption2).foregroundStyle(.white)
                        .padding(4)
                        .background(.red, in: .capsule)
                        .accessibilityHidden(true)
                }
            }
            .accessibilityValue(panels.badge > 0 ? Text(panels.badge, format: .number) : Text(verbatim: ""))
            .sheet(item: $panels.current) { panel in
                NavigationStack {
                    if let entry = panels.entry(panel) {
                        entry.view.toolbar {
                            ToolbarItem(placement: .cancellationAction) {
                                Button("mobile.computers.close") { panels.current = nil }
                            }
                        }
                    }
                }
            }
        }
    }
}
#endif
