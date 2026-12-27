import Foundation

// The types behind the generated `DesignTokens.swift`. No Apple UI framework, so Linux can test them.

/// An sRGB color with an opacity.
public struct RGBA: Hashable, Sendable {
    /// Red, green and blue from 0 to 1.
    public let red, green, blue: Double
    /// Opacity from 0 to 1.
    public let alpha: Double

    public init(red: Double, green: Double, blue: Double, alpha: Double = 1) {
        self.red = red
        self.green = green
        self.blue = blue
        self.alpha = alpha
    }

    public init(_ hex: UInt32, alpha: Double = 1) {
        self.init(
            red: Double((hex >> 16) & 0xFF) / 255,
            green: Double((hex >> 8) & 0xFF) / 255,
            blue: Double(hex & 0xFF) / 255,
            alpha: alpha
        )
    }

    /// The solid color that a person sees when this color lies on a solid background.
    public func over(_ background: RGBA) -> RGBA {
        func mix(_ top: Double, _ bottom: Double) -> Double { top * alpha + bottom * (1 - alpha) }
        return RGBA(
            red: mix(red, background.red),
            green: mix(green, background.green),
            blue: mix(blue, background.blue)
        )
    }
}

/// One color of the design, for light and dark.
public struct ColorToken: Hashable, Sendable {
    public let light: RGBA
    public let dark: RGBA

    public init(light: RGBA, dark: RGBA) {
        self.light = light
        self.dark = dark
    }
}

public enum TypeWeight: String, Hashable, Sendable {
    case regular = "Regular"
    case medium = "Medium"
    case semibold = "SemiBold"
    case bold = "Bold"
}

/// The iOS text style whose Dynamic Type curve scales a size.
public enum TypeScale: Hashable, Sendable {
    case largeTitle, title, title2, title3, headline, body, callout, subheadline, footnote, caption, caption2
}

/// One text style of the design.
public struct TypeToken: Hashable, Sendable {
    /// Brand font families, first choice first.
    public let faces: [String]
    /// Points at the default text size of the phone.
    public let size: CGFloat
    public let weight: TypeWeight
    public let textStyle: TypeScale

    public init(faces: [String], size: CGFloat, weight: TypeWeight, textStyle: TypeScale) {
        self.faces = faces
        self.size = size
        self.weight = weight
        self.textStyle = textStyle
    }

    /// The PostScript names to try for each letter. The UI faces come last, because
    /// Geist draws no Hebrew. iOS adds its own font for a script that no brand font draws.
    public var fontNames: [String] {
        let families = faces + FontTokens.ui.filter { !faces.contains($0) }
        return families.map { "\($0.replacing(" ", with: ""))-\(weight.rawValue)" }
    }
}

public enum TouchTarget {
    /// The smallest width and height, in points, of a part that a person can tap.
    public static let minimum: CGFloat = 44
}
