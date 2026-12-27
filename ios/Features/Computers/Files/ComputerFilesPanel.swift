#if canImport(SwiftUI) && canImport(UIKit)
import SwiftUI

/// The panel with the files of a computer. It has no button that changes a file.
struct ComputerFilesPanel: View {
    let model: ComputerFilesModel
    let blocks: ComputerFileBlocks

    @State private var query = ""

    var body: some View {
        Group {
            if let reason = model.lock {
                ContentUnavailableView {
                    Label("mobile.computers.locked.title", systemImage: "lock")
                } description: {
                    Text(LocalizedStringKey(ComputerFileFailure.locked(reason).textKey))
                } actions: {
                    Button("mobile.computers.locked.unlock") { Task { await model.refresh() } }
                }
            } else {
                files
            }
        }
        .navigationTitle("mobile.computer_files.title")
        // Not `task(id:)`: the start of the load changes the value, and that would cancel the load.
        .onChange(of: model.needsTree, initial: true) { _, needsTree in
            if needsTree { Task { await model.start() } }
        }
        // The page closes by itself when the computer turns files off.
        .navigationDestination(isPresented: Binding(
            get: { model.file != nil },
            set: { if !$0 { model.closeFile() } }
        )) {
            ComputerFileView(model: model, blocks: blocks)
        }
    }

    private var files: some View {
        List {
            if model.wasTurnedOff || model.folders.isEmpty {
                Text("mobile.computer_files.off")
            }
            switch model.search {
            case .none:
                ForEach(model.rows) { row in
                    ComputerFileRow(row: row) { act(on: row) }
                }
            case .searching:
                ProgressView("mobile.computer_files.searching")
            case .found(let matches):
                results(matches)
            case .failed(let failure):
                Text(LocalizedStringKey(failure.textKey))
                Button(LocalizedStringKey(failure.tryAgainKey)) { Task { await model.find(query) } }
            }
        }
        .searchable(text: $query, prompt: Text("mobile.computer_files.search"))
        .onSubmit(of: .search) { Task { await model.find(query) } }
        .onChange(of: query) { _, text in
            if text.isEmpty { Task { await model.find("") } }
        }
        .onChange(of: model.folder) { query = "" }
        .refreshable { await model.refresh() }
        .toolbar {
            if model.folders.count > 1 || (model.folder == nil && !model.folders.isEmpty) {
                Menu {
                    ForEach(model.folders) { folder in
                        Button { Task { await model.choose(folder) } } label: { Text(verbatim: ComputerText.path(folder.name)) }
                    }
                } label: {
                    Label("mobile.computer_files.folders", systemImage: "folder")
                }
            }
        }
    }

    @ViewBuilder
    private func results(_ matches: ComputerFileMatches) -> some View {
        if matches.paths.isEmpty { Text("mobile.computer_files.no_results") }
        ForEach(matches.paths, id: \.self) { path in
            Button { Task { await model.open(path) } } label: {
                Text(verbatim: ComputerText.path(path))
            }
        }
        if matches.isCut { Text("mobile.computer_files.more_results").foregroundStyle(.secondary) }
    }

    private func act(on row: ComputerFilesModel.Row) {
        Task {
            switch row.kind {
            case .folder: await model.toggle(row.path)
            case .file: await model.open(row.path)
            case .more, .failed: await model.loadMore(row.path)
            case .empty, .loading: break
            }
        }
    }
}

private struct ComputerFileRow: View {
    let row: ComputerFilesModel.Row
    let act: () -> Void

    var body: some View {
        content.padding(.leading, CGFloat(min(row.depth, 8)) * 16)
    }

    @ViewBuilder
    private var content: some View {
        switch row.kind {
        case .folder(let isOpen):
            Button(action: act) {
                Label {
                    Text(verbatim: ComputerText.path(row.name))
                } icon: {
                    Image(systemName: isOpen ? "chevron.down" : "chevron.forward")
                }
            }
            .accessibilityValue(
                Text(LocalizedStringKey(
                    isOpen ? "mobile.computer_files.folder_open" : "mobile.computer_files.folder_closed")))
        case .file:
            Button(action: act) {
                Label { Text(verbatim: ComputerText.path(row.name)) } icon: { Image(systemName: "doc") }
            }
        case .empty:
            Text("mobile.computer_files.folder_empty").foregroundStyle(.secondary)
        case .loading:
            ProgressView("mobile.computer_files.loading")
        case .more:
            Button("mobile.computer_files.more", action: act)
        case .failed(let failure):
            VStack(alignment: .leading) {
                Text(LocalizedStringKey(failure.textKey))
                Button(LocalizedStringKey(failure.tryAgainKey), action: act)
            }
        }
    }
}
#endif
