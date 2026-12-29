import Foundation
import Testing

@testable import SkynetAPI

private typealias Schemas = Components.Schemas

/// Decodes the answers in `Fixtures/answers.json` with the generated types. A backend test proves that the
/// server's own models write exactly these answers.
@Suite struct AnswerTests {
    private static let types: [String: any (Codable & Sendable).Type] = [
        "GET /account/notification-preferences": Schemas.NotificationPreferencesResponse.self,
        "PATCH /account/notification-preferences": Schemas.NotificationPreferencesResponse.self,
        "POST /account/delete": Schemas.AccountDeletionResult.self,
        "POST /account/export/link": Schemas.AccountExportLink.self,
        "POST /account/export/start": Schemas.AccountExportStatus.self,
        "GET /account/export/status": Schemas.AccountExportStatus.self,
        "GET /ai-consent": Schemas.AiConsentStatus.self,
        "PUT /ai-consent": Schemas.AiConsentStatus.self,
        "DELETE /ai-consent": Schemas.AiConsentStatus.self,
        "GET /agent/conversations": [Schemas.ConversationSummary].self,
        "GET /agent/conversations/{conversation_id}": Schemas.ConversationDetail.self,
        "PATCH /agent/conversations/{conversation_id}": Schemas.ConversationSummary.self,
        "POST /agent/media": Schemas.ChatMediaResponse.self,
        "GET /billing/wallet": Schemas.WalletResponse.self,
        "GET /billing/byok/keys": Schemas.ProviderKeysResponse.self,
        "POST /billing/byok/keys": Schemas.ProviderKeyResponse.self,
        "DELETE /billing/byok/keys/{key_id}": Schemas.ProviderKeysResponse.self,
        "POST /billing/byok/keys/{key_id}/verify": Schemas.ProviderKeyResponse.self,
        "GET /billing/byok/models": Schemas.ModelCatalogResponse.self,
        "POST /desktop/link/email/start": Schemas.EmailCodeStartResponse.self,
        "POST /desktop/link/email/verify": Schemas.LinkAuthorizeResponse.self,
        "POST /desktop/link/revoke": Operations.RevokeLink.Output.Ok.Body.JsonPayload.self,
        "GET /remote-control/computers": [Schemas.PhoneComputer].self,
        "POST /remote-control/computers/{computer_id}/commands": Schemas.BatchSent.self,
        "POST /desktop/link/token": Schemas.LinkTokenResponse.self,
        "GET /desktop/v1/balance": Schemas.DesktopBalance.self,
        "GET /desktop/v1/whoami": Schemas.DesktopWhoami.self,
        "GET /models": Schemas.ModelCatalogResponse.self,
        "GET /notifications": Schemas.NotificationPage.self,
        "DELETE /notifications": Schemas.RemovedFromInbox.self,
        "GET /notifications/unread-count": Schemas.UnreadCounts.self,
        "POST /notifications/read-all": Schemas.MarkedRead.self,
        "DELETE /notifications/{notification_id}": Schemas.RemovedFromInbox.self,
        "POST /notifications/{notification_id}/read": Schemas.MarkedRead.self,
        "PUT /notifications/push/devices": Schemas.PushDeviceState.self,
        "DELETE /notifications/push/devices": Schemas.PushDeviceState.self,
        "GET /optimizations": Schemas.PaginatedJobsResponse.self,
        "GET /optimizations/counts": Schemas.OptimizationCountsResponse.self,
        "POST /optimizations/agent-steer": Schemas.SteerMessageResponse.self,
        "POST /optimizations/agent-steer/withdraw": Schemas.SteerWithdrawResponse.self,
        "POST /optimizations/generalist-agent/confirm": Schemas.ConfirmApprovalResponse.self,
        "POST /optimizations/generalist-agent/input": Schemas.ConfirmApprovalResponse.self,
        "POST /optimizations/generalist-agent/subagent-stop": Schemas.SubagentStopResponse.self,
        "GET /optimizations/{optimization_id}": Schemas.OptimizationStatusResponse.self,
        "GET /optimizations/{optimization_id}/summary": Schemas.OptimizationSummaryResponse.self,
        "GET /optimizations/{optimization_id}/candidates": Schemas.RunCandidateList.self,
        "GET /optimizations/{optimization_id}/chat": Schemas.ConversationDetail.self,
        "GET /optimizations/{optimization_id}/repository/file": Schemas.BlackboxRepoFileResponse.self,
        "GET /optimizations/{optimization_id}/repository/tree": Schemas.BlackboxRepoTreeResponse.self,
        "GET /optimizations/{optimization_id}/logs": [Schemas.JobLogEntry].self,
        "POST /optimizations/{optimization_id}/cancel": Schemas.JobCancelResponse.self,
        "POST /optimizations/{optimization_id}/pause": Schemas.JobCancelResponse.self,
        "POST /optimizations/{optimization_id}/resume": Schemas.JobCancelResponse.self,
        "GET /agent/environments": Schemas.ChatEnvironmentList.self,
        "GET /blackbox/engines": Schemas.BlackboxEngineCatalogResponse.self,
        "GET /connectors": Schemas.ConnectorListResponse.self,
        "DELETE /connectors/{provider}": Schemas.ConnectorListResponse.self,
        "POST /connectors/{provider}/oauth/start": Schemas.OAuthStartResponse.self,
        "POST /connectors/{provider}/oauth/finish": Schemas.ConnectorListResponse.self,
        "GET /connectors/github/repos": Schemas.GithubRepositoriesResponse.self,
        "GET /connectors/github/branches": Schemas.GithubBranchesResponse.self,
        "GET /datasets/library": Schemas.DatasetListResponse.self,
        "GET /datasets/library/{dataset_id}": Schemas.DatasetSummary.self,
        "GET /datasets/library/{dataset_id}/rows": Schemas.DatasetRowsResponse.self,
        "GET /models/for-agent": Schemas.AgentModelCatalogResponse.self,
        "GET /optimizers": Schemas.OptimizerCatalogResponse.self,
        "POST /optimizations/{optimization_id}/restart": Schemas.JobCancelResponse.self,
        "GET /wizard/setup-draft": Schemas.SetupDraftSlot.self,
        "PUT /wizard/setup-draft": Schemas.SetupDraftSlot.self,
        "POST /wizard/setup-draft/lock": Schemas.SetupDraftLock.self,
        "GET /wizard/setup-draft/review": Schemas.SetupReviewResponse.self,
        "POST /wizard/setup-draft/submit": Schemas.OptimizationSubmissionResponse.self,
        "POST /wizard/update": Schemas.WizardUpdateResponse.self,
    ]

    private static func answers() throws -> [String: [Any]] {
        let url = try #require(
            Bundle.module.url(forResource: "answers", withExtension: "json", subdirectory: "Fixtures"))
        return try #require(try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: [Any]])
    }

    private func decode<Value: Decodable>(_ type: Value.Type, _ json: Any) throws -> Value {
        try JSONDecoder.skynetServer().decode(
            type, from: JSONSerialization.data(withJSONObject: json, options: .fragmentsAllowed))
    }

    /// Add a key to every object of an answer, as a newer server can. In a map, a new key has a value like the others.
    private func newer(_ json: Any) -> Any {
        switch json {
        case let object as [String: Any]:
            let known = object.mapValues(newer)
            // An empty object can be a map of any type, so it stays empty.
            guard let value = known.min(by: { $0.key < $1.key })?.value else { return known }
            return known.merging(["brand_new": value]) { old, _ in old }
        case let list as [Any]: return list.map(newer)
        default: return json
        }
    }

    @Test func everyRecordedAnswerHasAType() throws {
        #expect(try Set(Self.answers().keys) == Set(Self.types.keys))
    }

    @Test(arguments: types.keys.sorted()) func theServersAnswersDecode(_ route: String) throws {
        let type = try #require(Self.types[route])
        for answer in try #require(try Self.answers()[route]) { _ = try decode(type, answer) }
    }

    @Test(arguments: types.keys.sorted()) func anUnknownFieldBreaksNothing(_ route: String) throws {
        let type = try #require(Self.types[route])
        for answer in try #require(try Self.answers()[route]) { _ = try decode(type, newer(answer)) }
    }

    @Test func anUnknownValueKeepsItsText() throws {
        var run = try #require(try Self.answers()["GET /optimizations/{optimization_id}/summary"]?[0] as? [String: Any])
        let known = try decode(Schemas.OptimizationSummaryResponse.self, run)
        #expect(known.status.value1 == .pending)
        #expect(known.status.value2 == "pending")
        run["status"] = "brand_new"
        run["optimization_type"] = "brand_new"
        let new = try decode(Schemas.OptimizationSummaryResponse.self, run)
        #expect(new.status.value1 == nil)
        #expect(new.status.value2 == "brand_new")
        #expect(new.optimizationType.value2 == "brand_new")
    }

    @Test func aMissingOptionalFieldAndANullAreNil() throws {
        let full = try #require(
            try Self.answers()["GET /optimizations/{optimization_id}/summary"]?[0] as? [String: Any])
        for change in [Any?.none, NSNull()] {
            var run = full
            run["started_at"] = change
            #expect(try decode(Schemas.OptimizationSummaryResponse.self, run).startedAt == nil)
        }
    }

    /// The contract forbids the server to remove a field, so a type does not hide it.
    @Test func aMissingRequiredFieldFails() throws {
        var run = try #require(try Self.answers()["GET /optimizations/{optimization_id}/summary"]?[0] as? [String: Any])
        run["status"] = nil
        #expect(throws: DecodingError.self) { try decode(Schemas.OptimizationSummaryResponse.self, run) }
    }

    @Test func valuesArriveUnchanged() throws {
        let chats = try #require(try Self.answers()["GET /agent/conversations/{conversation_id}"])
        let chat = try decode(Schemas.ConversationDetail.self, chats[0])
        #expect(chat.title == "title שלום")
        #expect(chat.workspace?.repoProvider.value1 == .github)
        #expect(abs(chat.createdAt.timeIntervalSince1970 - 1_798_365_600.123456) < 0.000_01)
    }

    @Test(arguments: [
        ("2026-12-27T10:00:00Z", 0), ("2026-12-27T10:00:00.5Z", 0.5), ("2026-12-27T12:00:00.25+02:00", 0.25),
        ("2026-12-27T10:00:00+00:00", 0), ("2026-12-27T10:00:00", 0), ("2026-12-27T10:00:00.75", 0.75),
        ("2026-12-27T05:00:00-05:00", 0),
    ])
    func readsEachDateFormOfTheServer(_ text: String, fraction: Double) {
        #expect(Date(serverText: text)?.timeIntervalSince1970 == 1_798_365_600 + fraction)
    }

    @Test(arguments: ["", "today", "2026-12-27", ".5"]) func refusesATextThatIsNoDate(_ text: String) {
        #expect(Date(serverText: text) == nil)
    }
}
