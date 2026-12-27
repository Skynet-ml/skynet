import Foundation

/// The first line of an inbox row.
public enum NotificationLine: Equatable, Sendable {
    /// Product news: the headline as written.
    case text(String)
    /// A catalog key and its arguments, in the order that the catalog gives.
    case catalog(String, [String])
}

extension NotificationItem {
    private static let trafficCauses: Set<String> = ["sandbox_traffic", "sandbox_traffic_unmeasured"]

    /// The wording of `itemLine` on the web. Without the fact that a wording needs, the plain one shows.
    public func line(locale: Locale) -> NotificationLine {
        switch eventType {
        case "finished" where Self.trafficCauses.contains(facts.stopCause ?? ""):
            Self.item("finished_traffic")
        case "finished" where facts.noScore:
            Self.item("finished_no_score")
        case "finished", "new_best":
            if let score = facts.score, let delta = facts.delta {
                Self.item("\(eventType)_delta", Self.score(score, locale), Self.delta(delta, locale))
            } else if let score = facts.score {
                Self.item(eventType, Self.score(score, locale))
            } else {
                Self.item("\(eventType)_plain")
            }
        case "failed":
            facts.duration.map { Self.item("failed", Self.duration($0, locale)) } ?? Self.item("failed_plain")
        case "stuck":
            facts.score.map { Self.item("stuck", Self.score($0, locale)) } ?? Self.item("stuck_plain")
        case "budget_near":
            if let spent = facts.spent, let limit = facts.limit {
                Self.item("budget_near", Self.dollars(spent, locale), Self.dollars(limit, locale))
            } else {
                Self.item("budget_near_plain")
            }
        case "shared":
            if let actor = facts.actor, !actor.isEmpty {
                Self.item(["role", "transfer"].contains(facts.kind) ? "shared_\(facts.kind!)" : "shared_invite", actor)
            } else {
                Self.item("shared_plain")
            }
        case "product_news":
            .text(title)
        case _ where PushPreferences.chatEventTypes.contains(eventType):
            .catalog(PushPreferences.labelKey(eventType), [])
        default:
            Self.item("other")
        }
    }

    /// The second line: the name of the run, or the text of the news. A chat event has none,
    /// because the title of a chat comes from its first prompt. An error text never shows.
    public var secondLine: String? {
        let text: String? =
            switch eventType {
            case "product_news": facts.detail
            case _ where PushPreferences.chatEventTypes.contains(eventType): nil
            default: title
            }
        return text?.isEmpty == false ? text : nil
    }

    private static func item(_ name: String, _ arguments: String...) -> NotificationLine {
        .catalog("mobile.inbox.item.\(name)", arguments)
    }

    private static func score(_ value: Double, _ locale: Locale) -> String {
        value.formatted(
            .number.precision(.fractionLength(0...3)).rounded(rule: .toNearestOrAwayFromZero).locale(locale))
    }

    private static func delta(_ value: Double, _ locale: Locale) -> String {
        (value > 0 ? "+" : "") + score(value, locale)
    }

    private static func dollars(_ value: Double, _ locale: Locale) -> String {
        value.formatted(.currency(code: "USD").locale(locale))
    }

    private static func duration(_ seconds: Double, _ locale: Locale) -> String {
        let hours = seconds >= 3600
        return Duration.seconds(seconds).formatted(
            .units(
                allowed: [hours ? .hours : seconds >= 60 ? .minutes : .seconds],
                width: .abbreviated,
                fractionalPart: .show(length: hours ? 1 : 0)
            ).locale(locale))
    }
}
