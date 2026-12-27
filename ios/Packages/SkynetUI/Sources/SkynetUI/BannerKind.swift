/// What a banner tells. The color, the icon and the spoken word all follow from it.
public enum BannerKind: String, CaseIterable, Sendable {
    case info, success, warning, error

    /// The catalog key of the word that VoiceOver reads first, because color alone tells nothing.
    var spokenKey: String { "mobile.banner.\(rawValue)" }

    var colors: (accent: ColorToken, fill: ColorToken, border: ColorToken) {
        switch self {
        case .info: (ColorTokens.info, ColorTokens.muted, ColorTokens.border)
        case .success: (ColorTokens.success, ColorTokens.successDim, ColorTokens.successBorder)
        case .warning: (ColorTokens.warning, ColorTokens.warningDim, ColorTokens.warningBorder)
        case .error: (ColorTokens.danger, ColorTokens.dangerDim, ColorTokens.dangerBorder)
        }
    }
}
