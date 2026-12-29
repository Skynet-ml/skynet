#if canImport(SwiftUI) && canImport(PhotosUI) && canImport(UIKit)
import PhotosUI
import SwiftUI
import UniformTypeIdentifiers

/// The panel that adds photos and files to the draft of a computer chat.
struct ComputerAttachmentsPanel: View {
    let uploads: ComputerAttachmentUploads

    @State private var picked: [PhotosPickerItem] = []
    @State private var showsCamera = false
    @State private var showsFiles = false
    @State private var couldNotOpen = false

    var body: some View {
        List {
            Section {
                // The system picker needs no access to the photo library.
                PhotosPicker(
                    selection: $picked,
                    maxSelectionCount: ComputerAttachmentLimits.filesPerMessage,
                    matching: .images
                ) {
                    Label("mobile.computer_attachments.photos", systemImage: "photo.on.rectangle")
                }
                if UIImagePickerController.isSourceTypeAvailable(.camera) {
                    Button { showsCamera = true } label: {
                        Label("mobile.computer_attachments.camera", systemImage: "camera")
                    }
                }
                Button { showsFiles = true } label: {
                    Label("mobile.computer_attachments.files", systemImage: "folder")
                }
            } footer: {
                if uploads.hasTooManyFiles {
                    Text("mobile.computer_attachments.too_many")
                } else if couldNotOpen {
                    Text("mobile.computer_attachments.error.unreadable")
                }
            }
            Section {
                if uploads.items.isEmpty {
                    Text("mobile.computer_attachments.empty").foregroundStyle(.secondary)
                }
                ForEach(uploads.items) { item in
                    ComputerAttachmentRow(
                        item: item,
                        remove: { uploads.remove(item.id) },
                        tryAgain: { uploads.tryAgain(item.id) })
                }
            }
        }
        .navigationTitle("mobile.computer_attachments.title")
        .onChange(of: picked) { _, items in
            guard !items.isEmpty else { return }
            picked = []
            Task { await addPhotos(items) }
        }
        .fileImporter(isPresented: $showsFiles, allowedContentTypes: [.item], allowsMultipleSelection: true) {
            addFiles($0)
        }
        .fullScreenCover(isPresented: $showsCamera) {
            ComputerAttachmentCamera { file in
                showsCamera = false
                if let file { add([file], of: 1) }
            }
            .ignoresSafeArea()
        }
    }

    private func addPhotos(_ items: [PhotosPickerItem]) async {
        var files: [ComputerAttachmentFile] = []
        for item in items {
            if let photo = try? await item.loadTransferable(type: PickedPhoto.self) { files.append(photo.file) }
        }
        add(files, of: items.count)
    }

    private func addFiles(_ result: Result<[URL], any Error>) {
        let urls = (try? result.get()) ?? []
        let files = urls.compactMap { url in
            let isScoped = url.startAccessingSecurityScopedResource()
            defer { if isScoped { url.stopAccessingSecurityScopedResource() } }
            return try? ComputerAttachmentFile.copy(of: url)
        }
        add(files, of: urls.count)
    }

    private func add(_ files: [ComputerAttachmentFile], of count: Int) {
        couldNotOpen = files.count < count
        uploads.add(files)
    }
}

private struct ComputerAttachmentRow: View {
    let item: ComputerAttachmentUploads.Item
    let remove: () -> Void
    let tryAgain: () -> Void

    var body: some View {
        HStack {
            VStack(alignment: .leading) {
                Text(verbatim: item.name).lineLimit(1).truncationMode(.middle)
                if item.phase == .sending {
                    ProgressView(value: item.progress).accessibilityLabel(Text(status))
                } else {
                    Text(status).font(.footnote).foregroundStyle(.secondary)
                }
            }
            Spacer()
            if canTryAgain {
                Button(tryAgainLabel, action: tryAgain)
            }
            Button(action: remove) {
                Image(systemName: "xmark").frame(minWidth: 44, minHeight: 44)
            }
            .accessibilityLabel(Text(removeLabel))
        }
        .buttonStyle(.borderless)
    }

    private var removeLabel: LocalizedStringKey {
        switch item.phase {
        case .waiting, .sending, .waitingForConnection, .noAnswer, .locked: "mobile.computer_attachments.cancel"
        case .ready, .failed: "mobile.computer_attachments.remove"
        }
    }

    private var tryAgainLabel: LocalizedStringKey {
        if case .locked = item.phase { return "mobile.computers.locked.unlock" }
        return "mobile.computer_attachments.try_again"
    }

    private var canTryAgain: Bool {
        switch item.phase {
        case .waitingForConnection, .noAnswer, .locked: true
        case .failed(let failure): failure.canTryAgain
        case .waiting, .sending, .ready: false
        }
    }

    private var status: LocalizedStringKey {
        switch item.phase {
        case .waiting: "mobile.computer_attachments.waiting"
        case .sending: "mobile.computer_attachments.sending"
        case .waitingForConnection: "mobile.computer_attachments.waiting_connection"
        case .locked(.cancelled): "mobile.computers.locked.text"
        case .locked(.noPasscode): "mobile.computers.locked.no_passcode"
        case .ready: "mobile.computer_attachments.ready"
        case .failed(.tooLarge): "mobile.computer_attachments.error.too_large"
        case .failed(.unsupportedType): "mobile.computer_attachments.error.unsupported"
        case .failed(.storageFull): "mobile.computer_attachments.error.storage_full"
        case .failed(.diskFull): "mobile.computer_attachments.error.disk_full"
        case .failed(.tooManyUploads): "mobile.computer_attachments.error.rate_limited"
        case .failed(.unreadable): "mobile.computer_attachments.error.unreadable"
        case .noAnswer, .failed(.notSent): "mobile.computer_attachments.error.not_sent"
        }
    }
}

/// A photo as the picker gives it, before the location is removed.
private struct PickedPhoto: Transferable {
    let file: ComputerAttachmentFile

    static var transferRepresentation: some TransferRepresentation {
        FileRepresentation(importedContentType: .image) { PickedPhoto(file: try .copy(of: $0.file)) }
    }
}

extension ComputerAttachmentFile {
    /// Copies a picked file into the temporary folder of the app.
    static func copy(of url: URL) throws -> ComputerAttachmentFile {
        let copy = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.copyItem(at: url, to: copy)
        let type = UTType(filenameExtension: url.pathExtension)?.preferredMIMEType
        return ComputerAttachmentFile(
            url: copy, name: url.lastPathComponent, type: type ?? "application/octet-stream")
    }
}
#endif
