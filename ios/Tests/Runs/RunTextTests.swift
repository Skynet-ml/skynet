import Foundation
import SkynetCore
import Testing
@testable import Skynet

/// Checks the texts that the logic names against the texts that the built app holds.
@Suite struct RunTextTests {
    private static let problems: [RunControlProblem] = [
        .stateChanged, .notPausableYet, .notResumable, .attemptsUsedUp, .limitTooLow, .balanceEmpty, .unconfirmed,
        .notAllowed, .notFound, .other(status: 500),
    ] + MoneyNotice.allCases.map { .money($0) }

    private static let failures: [RunFailure] =
        [.unreachable, .unreadable] + [401, 403, 404, 418, 429, 500].map { .refused(status: $0, code: nil) }

    private static let contents: [RunFileContent] = [.text(""), .binary, .tooLarge, .missing, .changeDoesNotFit]

    private static let keys: [String] =
        (RunStatus.known + [RunStatus("new")]).map(\.textKey)
        + RunStatus.Group.allCases.map(\.textKey)
        + RunControl.allCases.flatMap { [$0.titleKey, $0.questionKey, $0.explanationKey] }
        + problems.map(\.textKey) + failures.map(\.textKey) + RunReason.allCases.map(\.textKey)
        + failures.flatMap { [$0.fileListTextKey, $0.fileTextKey] } + contents.compactMap(\.textKey)
        + ["mobile.runs.files.unchanged", "mobile.runs.files.cut"]
        + RunDetailScreen.Part.allCases.map { "mobile.runs.part.\($0.rawValue)" }

    @Test(arguments: ["en", "he", "ar"]) func eachKeyHasAText(language: String) throws {
        let path = try #require(Bundle.main.path(forResource: language, ofType: "lproj"))
        let bundle = try #require(Bundle(path: path))
        for key in Self.keys {
            #expect(bundle.localizedString(forKey: key, value: "missing", table: nil) != "missing", "\(key)")
        }
    }

    @Test func noTextSendsThePersonToPay() throws {
        let file = try #require(
            Bundle.main.url(
                forResource: "Localizable", withExtension: "strings", subdirectory: nil, localization: "en"))
        let texts = try #require(NSDictionary(contentsOf: file) as? [String: String])
        let runTexts = texts.filter { $0.key.hasPrefix("mobile.runs.") }
        #expect(!runTexts.isEmpty)
        for (key, value) in runTexts {
            // `%1$@` is a placeholder and not a price.
            let text = value.replacing(/%[0-9]+\$/, with: "%")
            for word in ["add funds", "add credit", "top up", "buy", "http", "$"] {
                #expect(!text.lowercased().contains(word), "\(key)")
            }
        }
    }
}
