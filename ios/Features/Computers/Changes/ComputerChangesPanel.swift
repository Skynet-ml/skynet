#if canImport(SwiftUI)
import SwiftUI

/// The panel with the changed files of a computer chat. It is read-only.
///
/// `diffBlock` draws the hunks of a unified diff. The app passes the diff block of SkynetUI.
struct ComputerChangesPanel<DiffBlock: View>: View {
    let changes: ComputerChanges
    @ViewBuilder let diffBlock: (String) -> DiffBlock

    var body: some View {
        List {
            if let failure = changes.listFailure {
                // The texts for a refused file do not fit the list.
                ComputerChangesFailureRow(failure: failure == .offline ? .offline : .other) { await changes.load() }
            }
            if let list = changes.list {
                Section {
                    if list.files.isEmpty {
                        Text("mobile.computer_changes.empty").foregroundStyle(.secondary)
                    }
                    ForEach(list.files) { file in
                        Button { Task { await changes.open(file.path) } } label: { ComputerChangedFileRow(file: file) }
                            .buttonStyle(.plain)
                    }
                } footer: {
                    VStack(alignment: .leading) {
                        if list.isCut { Text("mobile.computer_changes.cut") }
                        Text("mobile.computer_changes.commands")
                    }
                }
                if list.hidden > 0 {
                    LabeledContent("mobile.computer_changes.hidden", value: list.hidden, format: .number)
                }
            } else if changes.listFailure == nil {
                ProgressView().frame(maxWidth: .infinity)
            }
        }
        .navigationTitle("mobile.computer_changes.title")
        .task { await changes.load() }
        .refreshable { await changes.load() }
        .navigationDestination(isPresented: isOpen) {
            ComputerDiffView(changes: changes, diffBlock: diffBlock)
        }
    }

    private var isOpen: Binding<Bool> {
        Binding(get: { changes.openPath != nil }, set: { if !$0 { changes.close() } })
    }
}

private struct ComputerChangedFileRow: View {
    let file: ComputerChangedFile

    var body: some View {
        VStack(alignment: .leading) {
            Text(verbatim: ComputerText.path(file.path)).lineLimit(1).truncationMode(.middle)
            if let oldPath = file.oldPath {
                LabeledContent("mobile.computer_changes.old_name") {
                    Text(verbatim: ComputerText.path(oldPath)).lineLimit(1).truncationMode(.middle)
                }
                .font(.footnote)
            }
            HStack {
                Text(change).foregroundStyle(.secondary)
                Spacer()
                HStack {
                    Text(verbatim: "+\(file.added)").foregroundStyle(.green)
                        .accessibilityLabel(Text("mobile.computer_changes.added_lines"))
                        .accessibilityValue(Text(file.added, format: .number))
                    Text(verbatim: "−\(file.removed)").foregroundStyle(.red)
                        .accessibilityLabel(Text("mobile.computer_changes.removed_lines"))
                        .accessibilityValue(Text(file.removed, format: .number))
                }
                .monospacedDigit()
                .environment(\.layoutDirection, .leftToRight)
            }
            .font(.footnote)
        }
        .contentShape(.rect)
        .accessibilityElement(children: .combine)
    }

    private var change: LocalizedStringKey {
        switch file.change {
        case .added: "mobile.computer_changes.change.added"
        case .edited: "mobile.computer_changes.change.edited"
        case .deleted: "mobile.computer_changes.change.deleted"
        case .renamed: "mobile.computer_changes.change.renamed"
        }
    }
}

private struct ComputerDiffView<DiffBlock: View>: View {
    let changes: ComputerChanges
    @ViewBuilder let diffBlock: (String) -> DiffBlock

    var body: some View {
        ScrollView {
            VStack(alignment: .leading) {
                if let failure = changes.diffFailure {
                    ComputerChangesFailureRow(failure: failure) { await changes.tryDiffAgain() }
                }
                if let diff = changes.diff {
                    ComputerChangedFileRow(file: diff.file)
                    switch diff.file.note {
                    case .binary: Text("mobile.computer_changes.binary").foregroundStyle(.secondary)
                    case .noDiff: Text("mobile.computer_changes.no_diff").foregroundStyle(.secondary)
                    case nil: diffBlock(diff.text)
                    }
                    if diff.isCut {
                        Text("mobile.computer_changes.diff_cut").font(.footnote).foregroundStyle(.secondary)
                    }
                } else if changes.diffFailure == nil {
                    ProgressView().frame(maxWidth: .infinity)
                }
            }
            .padding()
        }
        .navigationTitle(Text(verbatim: ComputerText.path(changes.openPath ?? "")))
        .toolbar {
            ToolbarItemGroup(placement: .bottomBar) {
                Button("mobile.computer_changes.previous", systemImage: "chevron.up") {
                    Task { await changes.openPrevious() }
                }
                .disabled(changes.previousPath == nil)
                Spacer()
                Button("mobile.computer_changes.next", systemImage: "chevron.down") {
                    Task { await changes.openNext() }
                }
                .disabled(changes.nextPath == nil)
            }
        }
    }
}

private struct ComputerChangesFailureRow: View {
    let failure: ComputerChanges.Failure
    let tryAgain: @MainActor () async -> Void

    var body: some View {
        VStack(alignment: .leading) {
            Text(text)
            Button("mobile.computer_changes.try_again") { Task { await tryAgain() } }
                .buttonStyle(.borderless)
                .frame(minHeight: 44)
        }
    }

    private var text: LocalizedStringKey {
        switch failure {
        case .offline: "mobile.computer_changes.error.offline"
        case .notAllowed: "mobile.computer_changes.error.not_allowed"
        case .notFound: "mobile.computer_changes.error.not_found"
        case .other: "mobile.computer_changes.error.other"
        }
    }
}
#endif
