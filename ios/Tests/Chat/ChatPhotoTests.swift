#if canImport(ImageIO)
import CoreGraphics
import Foundation
import ImageIO
import SkynetCore
import Testing
import UniformTypeIdentifiers
@testable import Skynet

@Suite struct ChatPhotoTests {
    /// Draws noise, which a JPEG cannot make small, with a location and a turn in its metadata.
    private func photo(_ type: UTType, width: Int, height: Int) throws -> Data {
        var generator = SystemRandomNumberGenerator()
        let pixels = Data((0..<width * height).flatMap { _ in
            withUnsafeBytes(of: generator.next() as UInt32) { Array($0) }
        })
        let space = try #require(CGColorSpace(name: CGColorSpace.sRGB))
        let provider = try #require(CGDataProvider(data: pixels as CFData))
        let image = try #require(
            CGImage(
                width: width, height: height, bitsPerComponent: 8, bitsPerPixel: 32, bytesPerRow: width * 4,
                space: space, bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.noneSkipLast.rawValue),
                provider: provider, decode: nil, shouldInterpolate: false, intent: .defaultIntent))
        let data = NSMutableData()
        let name = type.identifier as CFString
        let file = try #require(CGImageDestinationCreateWithData(data as CFMutableData, name, 1, nil))
        let metadata: [CFString: Any] = [
            kCGImagePropertyOrientation: 6,
            kCGImagePropertyGPSDictionary: [
                kCGImagePropertyGPSLatitude: 32.0, kCGImagePropertyGPSLatitudeRef: "N",
                kCGImagePropertyGPSLongitude: 34.0, kCGImagePropertyGPSLongitudeRef: "E",
            ],
        ]
        CGImageDestinationAddImage(file, image, metadata as CFDictionary)
        #expect(CGImageDestinationFinalize(file))
        return data as Data
    }

    private func properties(_ data: Data) throws -> [CFString: Any] {
        let source = try #require(CGImageSourceCreateWithData(data as CFData, nil))
        return try #require(CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any])
    }

    @Test(arguments: [UTType.jpeg, .heic]) func aPhotoLosesItsLocationAndFits(type: UTType) throws {
        let data = try photo(type, width: 3000, height: 2000)
        #expect(try properties(data)[kCGImagePropertyGPSDictionary] != nil)
        let file = try ChatPhoto.file(data, name: "IMG_1.heic").get()
        #expect(file.kind == .image)
        #expect(file.data.starts(with: [0xFF, 0xD8, 0xFF]))
        #expect(file.data.count <= ChatFileLimit.imageBytes)
        let new = try properties(file.data)
        #expect(new[kCGImagePropertyGPSDictionary] == nil)
        // The turn is in the pixels now.
        let width = try #require(new[kCGImagePropertyPixelWidth] as? Int)
        let height = try #require(new[kCGImagePropertyPixelHeight] as? Int)
        #expect(width < height)
        #expect(new[kCGImagePropertyOrientation] as? Int ?? 1 == 1)
    }

    @Test func onlyAGIFKeepsItsFormat() throws {
        let png = try ChatPhoto.file(photo(.png, width: 40, height: 20), name: "a").get()
        #expect(png.data.starts(with: [0xFF, 0xD8, 0xFF]))
        #expect(try properties(png.data)[kCGImagePropertyGPSDictionary] == nil)
        let gif = try ChatPhoto.file(photo(.gif, width: 40, height: 20), name: "a").get()
        #expect(gif.data.starts(with: Data("GIF8".utf8)))
    }

    @Test func aFileThatIsNoPhotoIsRefused() {
        guard case .failure(.unsupported) = ChatPhoto.file(Data("text".utf8), name: "a.png") else {
            Issue.record("not refused")
            return
        }
    }
}
#endif
