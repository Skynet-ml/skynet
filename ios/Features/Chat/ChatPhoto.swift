import CoreGraphics
import Foundation
import ImageIO
import SkynetCore
import UniformTypeIdentifiers

/// Writes a photo again as a JPEG that the server takes. The new file has only the pixels: no location, no time
/// and no camera.
enum ChatPhoto {
    static func file(_ data: Data, name: String) -> Result<ChatFile, ChatDraftFile.Problem> {
        guard ChatPhotoRule.mustRewrite(data) else {
            return .success(ChatFile(name: rename(name, "gif"), kind: .image, data: data))
        }
        guard let source = CGImageSourceCreateWithData(data as CFData, nil),
            let properties = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
            let width = properties[kCGImagePropertyPixelWidth] as? Int,
            let height = properties[kCGImagePropertyPixelHeight] as? Int
        else { return .failure(.unsupported) }
        var last: (side: Int, image: CGImage)?
        var canWrite = true
        let photo = ChatPhotoRule.firstThatFits(longestSide: max(width, height)) { step in
            if last?.side != step.longestSide {
                last = image(source, longestSide: step.longestSide).map { (step.longestSide, $0) }
            }
            let data = last.flatMap { jpeg($0.image, quality: step.quality) }
            canWrite = data != nil
            return data
        }
        guard let photo else {
            return .failure(canWrite ? .tooLarge(limit: ChatFileLimit.imageBytes) : .unsupported)
        }
        return .success(ChatFile(name: rename(name, "jpg"), kind: .image, data: photo))
    }

    private static func rename(_ name: String, _ ending: String) -> String {
        "\((name as NSString).deletingPathExtension).\(ending)"
    }

    private static func image(_ source: CGImageSource, longestSide: Int) -> CGImage? {
        let options: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            // The new file does not say how to turn the photo, so its pixels must be turned.
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: longestSide,
        ]
        return CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary).flatMap(solid)
    }

    /// Puts a photo with clear parts on white, because a JPEG has none.
    private static func solid(_ image: CGImage) -> CGImage? {
        switch image.alphaInfo {
        case .none, .noneSkipFirst, .noneSkipLast: return image
        default: break
        }
        guard let space = CGColorSpace(name: CGColorSpace.sRGB),
            let context = CGContext(
                data: nil, width: image.width, height: image.height, bitsPerComponent: 8, bytesPerRow: 0, space: space,
                bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)
        else { return nil }
        let frame = CGRect(x: 0, y: 0, width: image.width, height: image.height)
        context.setFillColor(red: 1, green: 1, blue: 1, alpha: 1)
        context.fill(frame)
        context.draw(image, in: frame)
        return context.makeImage()
    }

    private static func jpeg(_ image: CGImage, quality: Double) -> Data? {
        let data = NSMutableData()
        let type = UTType.jpeg.identifier as CFString
        guard let file = CGImageDestinationCreateWithData(data as CFMutableData, type, 1, nil) else { return nil }
        CGImageDestinationAddImage(
            file, image, [kCGImageDestinationLossyCompressionQuality: quality] as CFDictionary)
        return CGImageDestinationFinalize(file) ? data as Data : nil
    }
}
