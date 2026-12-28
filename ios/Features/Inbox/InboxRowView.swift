import SkynetCore
import SkynetUI
import SwiftUI

struct InboxRowView: View {
    let item: NotificationItem
    let onOpen: () -> Void

    var body: some View {
        Button(action: onOpen) {
            HStack(alignment: .top, spacing: SpacingTokens.md) {
                icon.foregroundStyle((item.urgent ? ColorTokens.danger : ColorTokens.text2).color)
                VStack(alignment: .leading, spacing: SpacingTokens.xs) {
                    SkynetText(
                        item.line(locale: Localized.locale).localized,
                        style: item.isUnread ? TypeTokens.label : TypeTokens.body
                    )
                    if let secondLine = item.secondLine {
                        SkynetText(secondLine, style: TypeTokens.secondary, color: ColorTokens.text2)
                    }
                    SkynetText(time, style: TypeTokens.caption, color: ColorTokens.text3)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                if item.isUnread {
                    Circle()
                        .fill(ColorTokens.primaryFill.color)
                        .frame(width: SpacingTokens.sm, height: SpacingTokens.sm)
                        .padding(.top, SpacingTokens.sm)
                        .accessibilityHidden(true)
                }
            }
            .padding(.vertical, SpacingTokens.sm)
            .frame(minHeight: TouchTarget.minimum)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityElement(children: .combine)
        .accessibilityValue(Text(verbatim: item.isUnread ? Localized.text("mobile.inbox.unread") : ""))
    }

    private var time: String {
        item.createdAt.formatted(.relative(presentation: .named).locale(Localized.locale))
    }

    /// The icons of the web.
    private var icon: SkynetIcon {
        switch item.eventType {
        case "budget_near": SkynetIcon(.wallet)
        case "failed": SkynetIcon(.xCircle)
        case "finished": SkynetIcon(.check)
        case "new_best": SkynetIcon(.trophy)
        case "stuck": SkynetIcon(.hourglass)
        case "shared": SkynetIcon(.shareNetwork)
        case "product_news": SkynetIcon(.megaphone)
        case "approval_needed": SkynetIcon(.shieldCheck)
        case "question": SkynetIcon(.chatCenteredDots)
        case "answer_ready": SkynetIcon(.chatText)
        default: SkynetIcon(.bell)
        }
    }
}

extension NotificationLine {
    var localized: String {
        switch self {
        case .text(let text): text
        case .catalog(let key, let arguments):
            // A Swift call cannot spread an array into its arguments, and no wording has more than two.
            switch arguments.count {
            case 0: Localized.text(key)
            case 1: Localized.text(key, arguments[0])
            default: Localized.text(key, arguments[0], arguments[1])
            }
        }
    }
}
