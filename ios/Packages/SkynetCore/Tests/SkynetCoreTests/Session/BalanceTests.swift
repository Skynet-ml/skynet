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

    @Test(arguments: [
        ("billing.insufficient_funds", 402, .balanceTooLow),
        ("billing.insufficient_funds", nil, .balanceTooLow),
        ("billing.insufficient_balance", 402, .balanceTooLow),
        ("submit.preflight.no_wallet", nil, .balanceTooLow),
        ("artifacts.runtime.cap_reached", 402, .limitReached),
        ("budget.below_minimum", 422, .limitTooLow),
        ("budget.insufficient", 402, .notCovered),
        ("billing.a_later_code", 402, .notCovered),
        (nil, 402, .notCovered),
        ("optimization.not_found", 404, nil),
        (nil, nil, nil),
    ] as [(String?, Int?, MoneyNotice?)])
    func aMoneyErrorHasANotice(code: String?, status: Int?, notice: MoneyNotice?) {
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
