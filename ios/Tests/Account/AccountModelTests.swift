import Foundation
import SkynetCore
import Testing
@testable import Skynet

@MainActor @Suite struct AccountModelTests {
    private let launch = Launch()

    private func signedIn(_ body: (AppSession) async throws -> Void) async throws {
        try await launch.run {
            try await launch.signIn()
            try await body(launch.model.signedIn!)
        }
    }

    @Test func theBalanceIsANumberInTheFormatOfThePhone() async throws {
        try await signedIn { session in
            #expect(session.balance.text(locale: Locale(identifier: "en_US")) == nil)
            await session.balance.load()
            #expect(session.balance.text(locale: Locale(identifier: "en_US")) == "$12.34")
        }
    }

    @Test func anEmptyBalanceIsAStateAndNotAnError() async throws {
        try await signedIn { session in
            await launch.server.set("/billing/wallet", 200, #"{"balance_cents": 0}"#)
            await session.balance.load()
            #expect(session.balance.state == .empty)
            #expect(session.balance.failure == nil)
        }
    }

    @Test func aFailedLoadKeepsTheLastNumber() async throws {
        try await signedIn { session in
            await session.balance.load()
            await launch.server.drop("/billing/wallet")
            await session.balance.load()
            #expect(session.balance.failure == .offline)
            #expect(session.balance.state != .unknown)
        }
    }

    @Test func theExportStaysInMemory() async throws {
        try await signedIn { session in
            let export = AccountExportModel(client: session.client)
            await export.load()
            #expect(export.failure == .offline)
            await launch.server.set("/account/export?format=json", 200, #"{"account": 1}"#)
            await export.load()
            #expect(export.failure == nil)
            #expect(export.file == Data(#"{"account": 1}"#.utf8))
        }
    }

    @Test func activeRunsStopTheDeletionAndOfferTheRunsTab() async throws {
        try await signedIn { session in
            await launch.server.set("/account/delete", 409, #"{"code": "accounts.deletion_runs_active"}"#)
            let deletion = AccountDeletionModel(client: session.client)
            await deletion.sendCode()
            await deletion.submitCode("123456")
            #expect(deletion.state.failure?.opensRuns == true)
            #expect(deletion.state.failure?.textKey == "mobile.delete_account.runs_active")
            #expect(launch.model.screen == .tabs)
        }
    }

    @Test func aDeletedAccountGoesToSignIn() async throws {
        try await signedIn { session in
            await launch.server.set("/account/delete", 200, #"{"deleted_rows": 1, "anonymized_rows": 0}"#)
            let deletion = AccountDeletionModel(client: session.client)
            await deletion.sendCode()
            await deletion.submitCode("123456")
            try await launch.wait { launch.model.screen == .signIn }
            #expect(launch.model.notice == .accountDeleted)
        }
    }
}
