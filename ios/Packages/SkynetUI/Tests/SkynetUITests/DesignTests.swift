import Foundation
import Testing
@testable import SkynetUI

/// WCAG relative luminance and contrast, for solid colors.
private func contrast(_ first: RGBA, _ second: RGBA) -> Double {
    func luminance(_ color: RGBA) -> Double {
        func linear(_ value: Double) -> Double {
            value <= 0.04045 ? value / 12.92 : pow((value + 0.055) / 1.055, 2.4)
        }
        return 0.2126 * linear(color.red) + 0.7152 * linear(color.green) + 0.0722 * linear(color.blue)
    }
    let pair = [luminance(first), luminance(second)].sorted()
    return (pair[1] + 0.05) / (pair[0] + 0.05)
}

@Suite struct DesignTests {
    /// Each pair of text and background that a base part draws.
    static let textPairs: [(String, ColorToken, ColorToken)] = [
        ("text1 on background", ColorTokens.text1, ColorTokens.background),
        ("text2 on background", ColorTokens.text2, ColorTokens.background),
        ("text3 on background", ColorTokens.text3, ColorTokens.background),
        ("primary on background", ColorTokens.primary, ColorTokens.background),
        ("text3 on card", ColorTokens.text3, ColorTokens.card),
        ("primary button", ColorTokens.onInkFill, ColorTokens.inkFill),
        ("secondary button", ColorTokens.secondaryForeground, ColorTokens.secondary),
        ("destructive button", ColorTokens.onInkFill, ColorTokens.destructive),
        ("code", ColorTokens.codeText, ColorTokens.muted),
    ]

    @Test(arguments: textPairs) func textIsReadable(name: String, text: ColorToken, background: ColorToken) {
        #expect(contrast(text.light, background.light) >= 4.5, "\(name), light")
        #expect(contrast(text.dark, background.dark) >= 4.5, "\(name), dark")
    }

    @Test(arguments: BannerKind.allCases) func bannerIsReadable(kind: BannerKind) {
        let colors = kind.colors
        for (tint, icon, text, page) in [
            (colors.fill.light, colors.accent.light, ColorTokens.text1.light, ColorTokens.background.light),
            (colors.fill.dark, colors.accent.dark, ColorTokens.text1.dark, ColorTokens.background.dark),
        ] {
            #expect(contrast(text, tint.over(page)) >= 4.5)
            // A shape that carries meaning needs 3:1.
            #expect(contrast(icon, tint.over(page)) >= 3)
        }
    }

    @Test func colorUnpacksItsHexValue() {
        #expect(RGBA(0xFF8000) == RGBA(red: 1, green: 128.0 / 255, blue: 0))
        #expect(RGBA(0x000000, alpha: 0.5).over(RGBA(0xFFFFFF)) == RGBA(red: 0.5, green: 0.5, blue: 0.5))
    }

    @Test func fontsFallBackToTheUIFaces() {
        #expect(TypeTokens.title.fontNames == ["Geist-Bold", "Onest-Bold", "Heebo-Bold"])
        #expect(TypeTokens.code.fontNames == ["GeistMono-Regular", "Onest-Regular", "Heebo-Regular"])
    }

    @Test(arguments: [
        TypeTokens.display, TypeTokens.title, TypeTokens.heading, TypeTokens.body,
        TypeTokens.label, TypeTokens.secondary, TypeTokens.caption, TypeTokens.code,
    ])
    func everyFontShipsWithTheApp(token: TypeToken) {
        let package = URL(filePath: #filePath).deletingLastPathComponent().appending(path: "../..")
        let fonts = package.appending(path: "../../App/Resources/Fonts").standardizedFileURL
        for name in token.fontNames {
            #expect(FileManager.default.fileExists(atPath: fonts.appending(path: "\(name).ttf").path), "\(name)")
        }
    }

    @Test func onlyDirectionalIconsTurnAround() {
        for name in ["caret-right", "arrow-left", "arrow-bend-up-left", "sign-out", "paper-plane-right", "paper-plane"] {
            #expect(IconDirection.mirrors(name), "\(name)")
        }
        for name in ["x", "check", "arrow-up", "arrow-clockwise", "arrows-left-right", "arrows-out-simple", "caret-down", "hand-right", "paperclip"] {
            #expect(!IconDirection.mirrors(name), "\(name)")
        }
    }
}
