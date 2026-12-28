import Foundation
import PhotosUI
import SkynetCore
import SwiftUI
import UniformTypeIdentifiers

extension ChatPageStore {
    /// Adds photos from the photo library. Each one keeps its place in the message while the phone reads it.
    func addPhotos(_ items: [PhotosPickerItem]) async {
        var places: [(id: UUID, item: PhotosPickerItem, name: String)] = []
        for item in items {
            let name = photoNames.next(beside: composer.state.files.map(\.name))
            guard let id = composer.reserve(name, .image) else { break }
            places.append((id, item, name))
        }
        // One after the other: a decoded photo needs much memory.
        for (id, item, name) in places {
            guard let data = try? await item.loadTransferable(type: Data.self) else {
                composer.fill(id, .failure(.unsupported))
                continue
            }
            composer.fill(id, await Task.detached { ChatPhoto.file(data, name: name) }.value)
        }
    }
}

extension ChatComposer {
    /// Adds files from the Files app.
    func addFiles(_ urls: [URL]) async {
        var places: [(id: UUID, url: URL)] = []
        for url in urls {
            guard let id = reserve(url.lastPathComponent, ChatPickedFile.kind(url)) else { break }
            places.append((id, url))
        }
        for (id, url) in places {
            fill(id, await Task.detached { ChatPickedFile.read(url) }.value)
        }
    }
}

enum ChatPickedFile {
    static func kind(_ url: URL) -> ChatFile.Kind {
        guard let type = UTType(filenameExtension: url.pathExtension) else { return .document }
        // The system cannot draw an SVG, and the agent reads it as text.
        if type.conforms(to: .image) { return type.conforms(to: .svg) ? .document : .image }
        if type.conforms(to: .audio) { return .audio }
        return type.conforms(to: .movie) ? .video : .document
    }

    static func read(_ url: URL) -> Result<ChatFile, ChatDraftFile.Problem> {
        let isOpen = url.startAccessingSecurityScopedResource()
        defer { if isOpen { url.stopAccessingSecurityScopedResource() } }
        let kind = kind(url)
        // A photo gets smaller before its upload. Any other file must not fill the memory first.
        if kind != .image, let size = try? url.resourceValues(forKeys: [.fileSizeKey]).fileSize,
            size > ChatFileLimit.bytes
        {
            return .failure(.tooLarge(limit: ChatFileLimit.bytes))
        }
        guard let data = try? Data(contentsOf: url) else { return .failure(.unsupported) }
        if kind == .image { return ChatPhoto.file(data, name: url.lastPathComponent) }
        return .success(ChatFile(name: url.lastPathComponent, kind: kind, data: data))
    }
}
