#if canImport(UIKit)
import CoreText
import SwiftUI
import UIKit

extension ColorToken {
    /// The color for the current light or dark mode.
    public var color: Color {
        Color(uiColor: UIColor { [light, dark] traits in
            let value = traits.userInterfaceStyle == .dark ? dark : light
            return UIColor(red: value.red, green: value.green, blue: value.blue, alpha: value.alpha)
        })
    }
}

extension TypeScale {
    var textStyle: Font.TextStyle {
        switch self {
        case .largeTitle: .largeTitle
        case .title: .title
        case .title2: .title2
        case .title3: .title3
        case .headline: .headline
        case .body: .body
        case .callout: .callout
        case .subheadline: .subheadline
        case .footnote: .footnote
        case .caption: .caption
        case .caption2: .caption2
        }
    }
}

enum BrandFonts {
    /// Registers the font files of the app once, before the first text needs them.
    private static let registered: Void = {
        for url in Bundle.main.urls(forResourcesWithExtension: "ttf", subdirectory: nil) ?? [] {
            CTFontManagerRegisterFontsForURL(url as CFURL, .process, nil)
        }
    }()

    static func font(_ token: TypeToken, size: CGFloat, isItalic: Bool = false) -> Font {
        _ = registered
        let descriptors = token.fontNames.map { UIFontDescriptor(name: $0, size: size) }
        // SwiftUI's own custom font has no cascade, so Hebrew would leave the brand font.
        var descriptor = descriptors[0].addingAttributes([.cascadeList: Array(descriptors.dropFirst())])
        if isItalic {
            // The brand fonts have no italic file, so the letters lean.
            let lean = CGAffineTransform(a: 1, b: 0, c: 0.2, d: 1, tx: 0, ty: 0)
            descriptor = descriptor.addingAttributes([.matrix: NSValue(cgAffineTransform: lean)])
        }
        return Font(UIFont(descriptor: descriptor, size: size) as CTFont)
    }
}

private struct TypeTokenModifier: ViewModifier {
    let token: TypeToken
    @ScaledMetric private var size: CGFloat

    init(token: TypeToken) {
        self.token = token
        _size = ScaledMetric(wrappedValue: token.size, relativeTo: token.textStyle.textStyle)
    }

    func body(content: Content) -> some View {
        content.font(BrandFonts.font(token, size: size))
    }
}

extension View {
    /// Sets a text style of the design. The size follows Dynamic Type.
    public func skynetFont(_ token: TypeToken) -> some View {
        modifier(TypeTokenModifier(token: token))
    }

    /// Makes the tap area at least 44 by 44 points.
    func touchTarget() -> some View {
        frame(minWidth: TouchTarget.minimum, minHeight: TouchTarget.minimum)
            .contentShape(Rectangle())
    }
}
#endif
