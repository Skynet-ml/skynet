import CoreGraphics
import Foundation
import ImageIO

/// Reads a picture of the computer in a size that the memory of a phone can hold.
enum ComputerFilePicture {
    enum Reading: Equatable {
        case picture(CGImage)
        case tooLarge
        /// The bytes are not a picture that the phone knows.
        case unreadable
    }

    /// A photo of 48 megapixels fits. A small file can name a much larger size, and then the decoder takes the memory.
    static let mostPixels = 50_000_000
    /// More than the longest side of an iPhone screen.
    static let longestSide = 3000

    /// Not on the main actor: a large picture takes long.
    nonisolated static func read(_ data: Data) async -> Reading {
        // The header gives the size, so nothing is decoded before the check.
        guard let source = CGImageSourceCreateWithData(data as CFData, [kCGImageSourceShouldCache: false] as CFDictionary),
            let properties = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
            let width = properties[kCGImagePropertyPixelWidth] as? Int,
            let height = properties[kCGImagePropertyPixelHeight] as? Int
        else { return .unreadable }
        let (pixels, isOver) = width.multipliedReportingOverflow(by: height)
        guard !isOver, pixels <= mostPixels else { return .tooLarge }
        let options: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            // Decode here, and not when the screen draws the picture.
            kCGImageSourceShouldCacheImmediately: true,
            kCGImageSourceThumbnailMaxPixelSize: min(max(width, height), longestSide),
        ]
        return CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary).map(Reading.picture) ?? .unreadable
    }
}
