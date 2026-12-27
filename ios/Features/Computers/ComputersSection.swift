#if canImport(SwiftUI) && canImport(UIKit)
import SkynetCore
import SwiftUI

/// Finds a text by its key, for keys that are not literals or that have a value.
func computerText(_ key: String, _ values: any CVarArg...) -> String {
    let text = String(localized: String.LocalizationValue(key))
    return values.isEmpty ? text : String(format: text, locale: .current, arguments: values)
}

/// The Computers section of the Chat tab. Put it in a `List` in a `NavigationStack`.
struct ComputersSection: View {
    let model: ComputersModel
    @Binding var openComputerID: String?
    @State private var addModel: AddComputerModel?

    var body: some View {
        Section {
            ForEach(model.rows ?? []) { row in
                if row.status == .notPaired {
                    ComputerRowView(row: row)
                } else {
                    Button {
                        if model.select(row.id) != nil { openComputerID = row.id }
                    } label: {
                        ComputerRowView(row: row)
                    }
                    .buttonStyle(.plain)
                }
            }
            if let failure = model.loadFailure {
                Text(computerText(failure.textKey)).foregroundStyle(.secondary)
                Button("mobile.computers.try_again") { Task { await model.load() } }
            } else if model.rows == nil {
                ProgressView()
            }
            Button("mobile.computers.add") { addModel = model.makeAddModel() }
                .sheet(item: $addModel, onDismiss: { Task { await model.load() } }) { add in
                    AddComputerView(model: add)
                }
        } header: {
            // A modifier on a section can run for each row, so it is on the header.
            Text("mobile.computers.title").task { await model.load() }
        } footer: {
            Text("mobile.computers.help")
        }
    }
}

extension AddComputerModel: Identifiable {}

struct ComputerRowView: View {
    let row: ComputersModel.Row

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(verbatim: row.name).font(.headline)
            HStack(spacing: 6) {
                if row.status != .notPaired {
                    Circle()
                        .fill(row.status == .online ? Color.green : Color.secondary)
                        .frame(width: 8, height: 8)
                        .accessibilityHidden(true)
                }
                Text(verbatim: details).font(.subheadline).foregroundStyle(.secondary)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
    }

    private var details: String {
        var parts: [String] = []
        if let platform = row.platform { parts.append(computerText(platform.textKey)) }
        switch row.status {
        case .notPaired:
            parts.append(computerText("mobile.computers.not_paired"))
        case .online:
            parts.append(computerText("mobile.computers.online"))
        case .offline(let lastSeen):
            parts.append(computerText("mobile.computers.offline"))
            if let lastSeen {
                let time = lastSeen.formatted(.relative(presentation: .named))
                parts.append(computerText("mobile.computers.last_seen", time))
            }
        }
        return parts.formatted(.list(type: .and, width: .narrow))
    }
}

/// The paired computers in Account, each with "Remove".
struct PairedComputersSection: View {
    let model: ComputersModel
    @State private var removing: ComputersModel.Row?

    var body: some View {
        Section {
            ForEach((model.rows ?? []).filter { $0.status != .notPaired }) { row in
                VStack(alignment: .leading) {
                    ComputerRowView(row: row)
                    Button("mobile.computers.remove", role: .destructive) { removing = row }
                        .buttonStyle(.borderless)
                        .accessibilityLabel(computerText("mobile.computers.remove_name", row.name))
                }
            }
            if let failure = model.removeFailure {
                Text(computerText(failure.textKey)).foregroundStyle(.red)
            }
        } header: {
            Text("mobile.computers.title")
                .task { await model.load() }
                .alert(
                    computerText("mobile.computers.remove_title", removing?.name ?? ""),
                    isPresented: Binding(get: { removing != nil }, set: { if !$0 { removing = nil } }),
                    presenting: removing
                ) { row in
                    Button("mobile.computers.remove", role: .destructive) { Task { await model.remove(row.id) } }
                    Button("mobile.computers.cancel", role: .cancel) {}
                } message: { _ in
                    Text("mobile.computers.remove_text")
                }
        }
    }
}
#endif
