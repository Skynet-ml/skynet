import Foundation
import Testing
@testable import SkynetCore

@Suite struct BalanceTests {
    @Test(arguments: [
        (-5, .empty),
        (0, .empty),
        (1, .available(Decimal(string: "0.01")!)),
        (1234, .available(Decimal(string: "12.34")!)),
    ] as [(Int, BalanceState)])
    func theWalletAnswerGivesTheState(cents: Int, state: BalanceState) throws {
        let body = Data(#"{"balance_cents": \#(cents), "usage": [], "pricing": {"usage_markup": 1.1}}"#.utf8)
        #expect(try JSONDecoder().decode(BalanceState.self, from: body) == state)
    }

    /// Each money code of the backend, with the status that the backend sends. Nil: the code comes in the body of
    /// a 200 answer or in a stream. A test with 402 for each code would hide a code that the map does not have.
    @Test(arguments: [
        ("billing.insufficient_funds", 402, .balanceTooLow),
        ("billing.insufficient_funds", nil, .balanceTooLow),
        ("continuous.paused_funds", nil, .balanceTooLow),
        ("submit.preflight.no_funds", nil, .balanceTooLow),
        ("submit.preflight.no_funds_more", nil, .balanceTooLow),
        ("submit.preflight.no_funds_preview", nil, .balanceTooLow),
        ("submit.preflight.no_wallet", nil, .balanceTooLow),
        ("submit.preflight.cannot_fund", nil, .balanceTooLow),
        ("artifacts.bridge.cap_reached", 402, .limitReached),
        ("artifacts.runtime.cap_reached", 402, .limitReached),
        ("submit.preflight.budget_exhausted", nil, .limitReached),
        ("budget.below_minimum", 409, .limitTooLow),
        ("budget.invalid", 422, .limitTooLow),
        ("optimization.resume_budget_projected", 409, .limitTooLow),
        ("submit.preflight.budget_setup", nil, .limitTooLow),
        ("submit.preflight.budget_limit", nil, .limitTooLow),
        ("submit.preflight.budget_sandboxes", nil, .limitTooLow),
        ("budget.insufficient", 402, .notCovered),
        ("artifacts.bridge.budget_needed", 409, .notCovered),
        ("artifacts.runtime.budget_needed", 409, .notCovered),
    ] as [(String, Int?, MoneyNotice)])
    func eachMoneyCodeOfTheBackendHasItsNotice(code: String, status: Int?, notice: MoneyNotice) {
        #expect(MoneyNotice(code: code, status: status) == notice)
        // Without the status, only the map can know the code.
        #expect(MoneyNotice(code: code) == notice)
    }

    @Test(arguments: [
        ("billing.a_later_code", 402, .notCovered),
        (nil, 402, .notCovered),
        // The server failed here; the limit of the person is not the cause.
        ("budget.invalid", 503, nil),
        ("budget.pending", 409, nil),
        ("optimization.not_found", 404, nil),
        (nil, nil, nil),
    ] as [(String?, Int?, MoneyNotice?)])
    func anotherErrorIsAboutMoneyOnlyWithStatus402(code: String?, status: Int?, notice: MoneyNotice?) {
        #expect(MoneyNotice(code: code, status: status) == notice)
    }

    @Test(arguments: [
        ("accounts.deletion_runs_active", .runsActive),
        ("accounts.deletion_image_active", .imageActive),
        ("accounts.deletion_storage_unavailable", .storageUnavailable),
        ("something.new", .failed),
        (nil, .failed),
    ] as [(String?, AccountDeletionNotice)])
    func aDeletionErrorHasANotice(code: String?, notice: AccountDeletionNotice) {
        #expect(AccountDeletionNotice(code: code) == notice)
    }

    @Test func eachNoticeIsAMobileString() {
        let keys = MoneyNotice.allCases.map(\.rawValue) + AccountDeletionNotice.allCases.map(\.rawValue)
        #expect(keys.allSatisfy { $0.hasPrefix("mobile.") })
        #expect(Set(keys).count == keys.count)
    }
}
