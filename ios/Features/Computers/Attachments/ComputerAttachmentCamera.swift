#if canImport(SwiftUI) && canImport(UIKit)
import SwiftUI
import UIKit

/// The system camera. It gives one photo, or nil when the person cancels.
struct ComputerAttachmentCamera: UIViewControllerRepresentable {
    let done: (ComputerAttachmentFile?) -> Void

    func makeCoordinator() -> Coordinator { Coordinator(done: done) }

    func makeUIViewController(context: Context) -> UIImagePickerController {
        let camera = UIImagePickerController()
        camera.sourceType = .camera
        camera.delegate = context.coordinator
        return camera
    }

    func updateUIViewController(_ camera: UIImagePickerController, context: Context) {}

    final class Coordinator: NSObject, UIImagePickerControllerDelegate, UINavigationControllerDelegate {
        private let done: (ComputerAttachmentFile?) -> Void

        init(done: @escaping (ComputerAttachmentFile?) -> Void) {
            self.done = done
        }

        func imagePickerController(
            _ camera: UIImagePickerController,
            didFinishPickingMediaWithInfo info: [UIImagePickerController.InfoKey: Any]
        ) {
            let url = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
            guard let data = (info[.originalImage] as? UIImage)?.jpegData(compressionQuality: 0.9),
                (try? data.write(to: url)) != nil
            else { return done(nil) }
            done(ComputerAttachmentFile(url: url, name: "photo.jpg", type: "image/jpeg"))
        }

        func imagePickerControllerDidCancel(_ camera: UIImagePickerController) {
            done(nil)
        }
    }
}
#endif
