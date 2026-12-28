import Foundation
import Testing

@testable import SkynetCore

@MainActor
struct RunSetupReviewTests {
    let server = FakeSetupServer()
    let clock = SetupClock()
    let store = RunSetupStore(defaults: UserDefaults(suiteName: UUID().uuidString)!, account: "dana")

    private func model(pendingStart: RunSetupPendingStart? = nil) -> RunSetupReviewModel {
        var count = 0
        return RunSetupReviewModel(
            conversationID: "chat-1", connection: server, writer: "phone-1", store: store,
            pendingStart: pendingStart, pace: clock.pace,
            newKey: {
                count += 1
                return "key-\(count)"
            })
    }

    private func opened() async -> RunSetupReviewModel {
        let model = model()
        await open(model)
        return model
    }

    /// Waits for the first look at the lease and the review.
    private func open(_ model: RunSetupReviewModel) async {
        let sleeps = clock.sleeps.count
        model.open()
        await setupEventually("the review opens") { clock.sleeps.count > sleeps }
    }

    /// Waits for the next look at the lease.
    private func nextLook() async {
        let sleeps = clock.sleeps.count
        clock.wake()
        await setupEventually("the lease is read again") { clock.sleeps.count > sleeps }
    }

    private var keys: [String?] { server.submits.map(\.idempotencyKey) }

    // MARK: Parts that stay on the computer

    /// The server puts the value back into each save from a phone.
    @Test func aTypedSecretStaysWithEachChangeAndBlocksOnlyTheStart() async throws {
        server.unsupported = ["typed_secrets"]
        server.typedSecrets = ["TOKEN"]
        let model = await opened()
        #expect(model.state.onComputer == [.onComputer(.newSecret(name: nil))])
        model.setLimit(cents: 100)
        await model.setModel(.init(name: "openai/gpt-large", label: "Large", payment: .credit))
        await model.setEngine(.init(id: "gepa", label: "GEPA", isAvailable: true))
        #expect(server.model == "openai/gpt-large")
        #expect(server.engine == "gepa")
        #expect(server.typedSecrets == ["TOKEN"])
        #expect(model.state.notice == nil)
        #expect(!model.state.canStart)
    }

    /// The repository needs a secret that nobody saved. The draft holds no value that a save could erase.
    @Test func aSetupWithOtherPartsOfTheComputerCanStillChange() async {
        server.unsupported = ["repository_secrets"]
        let model = await opened()
        #expect(model.state.canChange)
        #expect(!model.state.canStart)
    }

    // MARK: Review

    @Test func aReadySetupCanStart() async {
        let model = await opened()
        let review = model.state.review
        #expect(review?.goal == "Make the parser faster")
        #expect(review?.repository == "octo/parser")
        #expect(review?.branch == "main")
        #expect(review?.editablePaths == ["src"])
        #expect(review?.metric == "def score(): ...")
        #expect(review?.inputs == RunSetupInputs(rowCount: 12, label: "cases", fields: ["text"]))
        #expect(review?.engine == "auto")
        #expect(model.state.payments == ["reflection_model": .credit])
        #expect(model.state.limitCents == 300)
        #expect(model.state.blockers.isEmpty)
        #expect(model.state.canStart)
    }

    @Test(arguments: [
        ("task_objective", RunSetupField.goal), ("repository", .repository), ("dataset", .inputs),
        ("reflection_model_config", .model), ("metric_code", .metric), ("split", .inputs), ("commit", .repository),
        ("editable_paths", .paths), ("engine", .engine), ("ascent_toml", .other("ascent_toml")),
    ])
    func aMissingFieldBlocksTheStart(name: String, field: RunSetupField) async {
        server.missing = [name]
        let model = await opened()
        #expect(model.state.blockers == [.missing(field)])
        #expect(!model.state.canStart)
        await model.start()
        #expect(server.submits.isEmpty)
    }

    @Test(arguments: [
        ("local_folder", RunSetupDesktopPart.localFolder), ("deleted_files", .localFolder),
        ("subscription_cli", .localCLI), ("engine", .shinkaEvolve), ("optimizer.budget", .engineSettings),
        ("typed_secrets", .newSecret(name: nil)), ("repository_secrets", .newSecret(name: nil)),
        ("inputs.split", .inputs), ("workspace.metricCli", .metricCode), ("local_mode", .other("local_mode")),
    ])
    func aPartThatStaysOnTheComputerIsNamed(name: String, part: RunSetupDesktopPart) async {
        server.unsupported = [name, name]
        let model = await opened()
        #expect(model.state.blockers == [.onComputer(part)])
        #expect(!model.state.canStart)
    }

    @Test func aSecretThatCannotGoIsNamed() async {
        func secret(_ name: String, id: String?, issue: String?) -> [String: Any] {
            ["name": name, "host": "api.example.com", "saved_secret_id": id ?? NSNull(), "issue": issue ?? NSNull()]
        }
        server.missing = ["repo_path"]
        server.secrets = [
            secret("NEW", id: nil, issue: "not_saved"), secret("HOST", id: nil, issue: "host_not_approved"),
            secret("SAVED", id: "s1", issue: nil),
        ]
        let model = await opened()
        #expect(
            model.state.blockers == [
                .missing(.localFolder), .onComputer(.localFolder), .onComputer(.newSecret(name: "NEW")),
                .onComputer(.secretHost(name: "HOST")),
            ])
    }

    /// The rule of the server: a clear refusal stops each run, and another error only a run whose metric it hides.
    @Test(arguments: [
        ("connectors.not_found", RunSetupProblem.notFound, true), ("connectors.rejected", .other(status: 0), true),
        ("connectors.expired", .gitHubNeeded, false), ("connectors.reconnect_required", .gitHubNeeded, false),
        ("connectors.unreachable", .other(status: 0), false), ("connectors.rate_limited", .other(status: 0), false),
    ])
    func anErrorOfTheRepositoryStopsWhatItStopsOnTheServer(
        code: String, problem: RunSetupProblem, isRefusal: Bool
    ) async {
        for (hasDraftMetric, hasGoal) in [(true, true), (true, false), (false, true), (false, false)] {
            server.repositoryError = code
            server.hasDraftMetric = hasDraftMetric
            server.missing = hasGoal ? [] : ["task_objective"]
            let model = model()
            var asked = 0
            model.onNeedsGitHub = { asked += 1 }
            await open(model)
            let blocks = isRefusal || !hasDraftMetric
            // Nobody read the metric, so it is not missing.
            var blockers: [RunSetupBlocker] = hasGoal ? [] : [.missing(.goal)]
            if blocks { blockers.append(.repository(problem)) }
            #expect(model.state.blockers == blockers)
            #expect(model.state.canStart == (!blocks && hasGoal))
            #expect((asked > 0) == (blocks && problem == .gitHubNeeded))
            model.close()
        }
    }

    /// The server reads no repository for these setups, so it cannot know whether the metric is there.
    @Test func aMetricThatNobodyLookedForIsNotMissing() async {
        server.hasDraftMetric = false
        for name in ["typed_secrets", "local_folder"] {
            server.unsupported = [name]
            let model = await opened()
            #expect(model.state.missing.isEmpty)
            #expect(model.state.onComputer.count == 1 && !model.state.canStart)
            model.close()
        }
        server.unsupported = []
        for name in ["commit", "repository"] {
            server.missing = [name]
            let model = await opened()
            #expect(model.state.blockers == [.missing(.repository)])
            model.close()
        }
    }

    /// The server knows no other reason, or one that this version does not know.
    @Test func aSetupThatIsNotReadyNeverStarts() throws {
        let review = try RunSetupContract.review(SetupJSON(["revision": 1, "ready": false]))
        #expect(review.repositoryProblem == .other(status: 0))
    }

    @Test func aReviewWithUnknownPartsStillReads() throws {
        let review = try RunSetupContract.review(
            SetupJSON(["revision": 1, "ready": true, "models": [["role": 1]], "missing": "x"]))
        #expect(review.models.isEmpty)
        #expect(review.repositoryProblem == nil)
        let command = try RunSetupContract.review(
            SetupJSON(["revision": 1, "ready": true, "metric": ["command": ["python", "score.py"]]]))
        #expect(command.metric == "python score.py")
        #expect(throws: RunSetupFailure.unreadable) { try RunSetupContract.review(SetupJSON(["goal": "x"])) }
    }

    @Test func aSetupThatIsGoneIsNotAnError() async {
        server.hasSetup = false
        let model = await opened()
        #expect(model.state.phase == .noSetup)
        #expect(!model.state.canStart)
    }

    @Test func aFailedLoadCanBeRepeated() async {
        server.isOnline = false
        let model = await opened()
        #expect(model.state.phase == .failed(.noConnection))
        #expect(model.state.isOffline)
        server.isOnline = true
        await nextLook()
        #expect(model.state.phase == .ready)
        #expect(model.state.canStart)
    }

    // MARK: Money

    @Test func aBudgetIsAFactWithNoAmount() async {
        server.limit = nil
        let model = await opened()
        #expect(model.state.blockers == [.limitMissing])
        model.setLimit(cents: 2000)
        #expect(model.state.blockers == [.limitAboveBalance])
        #expect(!model.state.canStart)
        model.setLimit(cents: 1000)
        #expect(model.state.canStart)
        model.setLimit(cents: 0)
        #expect(model.state.blockers == [.limitMissing])
    }

    @Test func anEmptyBalanceBlocksTheStart() async {
        server.balance = 0
        let model = await opened()
        #expect(model.state.blockers == [.balanceEmpty])
        #expect(!model.state.canStart)
    }

    @Test(arguments: [
        (402, "billing.insufficient_funds", RunSetupProblem.balanceEmpty),
        (402, "budget.insufficient", .notCovered), (402, "new.code", .notCovered),
        (422, "budget.invalid", .limitTooLow), (400, "billing.byok_model_not_served", .keyFailed),
        (400, "submission.byok_provider_unsupported", .keyFailed), (400, "submission.validation_failed", .checkFailed),
        (409, "quota.reached", .tooManyRuns), (429, "quota.concurrent_reached", .tooManyRuns),
        (422, "wizard.setup_draft.unsupported", .onComputer), (422, "wizard.setup_draft.incomplete", .fieldMissing),
        (403, "ai_consent.required", .consentNeeded), (409, "user.storage.quota_exceeded", .storageFull),
        (418, "x", .other(status: 418)),
    ])
    func aRefusalHasNoServerText(status: Int, code: String, problem: RunSetupProblem) async {
        let model = await opened()
        server.intercept = { $0.target.contains("/submit") ? .error(status, code) : nil }
        await model.start()
        #expect(model.state.notice == .problem(problem))
        #expect(model.state.startedRunID == nil)
        #expect(model.state.pendingStart == nil)
        let shown = String(describing: model.state).lowercased()
        #expect(!shown.contains("$") && !shown.contains("http") && !shown.contains("add funds"))
    }

    // MARK: Payment

    @Test func aRunWithAKeySendsTheKey() async throws {
        server.secrets = [["name": "TOKEN", "host": "a.example", "saved_secret_id": "s1", "issue": NSNull()]]
        let model = await opened()
        model.setPayment(.key(provider: "other"), role: "reflection_model")
        #expect(model.state.payments["reflection_model"] == .credit)
        model.setPayment(.key(provider: "openai"), role: "reflection_model")
        await model.start()
        #expect(model.state.startedRunID == "run-1")
        // The server refuses each other field.
        let body = try SetupJSON(data: server.submits[0].body!)
        #expect(
            body.object?.keys.sorted() == [
                "conversation_id", "max_cost_cents", "payments", "revision", "saved_secret_ids", "writer",
            ])
        #expect(body["conversation_id"].string == "chat-1")
        #expect(body["revision"].int == 3)
        #expect(body["max_cost_cents"].int == 300)
        #expect(body["saved_secret_ids"].strings == ["s1"])
        #expect(body["writer"].string == "phone-1")
        let payment = body["payments"].array![0].object as? [String: String]
        #expect(payment == ["role": "reflection_model", "token_source": "byok", "byok_provider": "openai"])
        #expect(server.submits[0].target == "/wizard/setup-draft/submit")
    }

    @Test func aCreditPaymentNamesNoProvider() async throws {
        let model = await opened()
        await model.start()
        let body = try SetupJSON(data: server.submits[0].body!)
        let payment = body["payments"].array![0].object as? [String: String]
        #expect(payment == ["role": "reflection_model", "token_source": "managed"])
    }

    @Test func creditThatHasNoPriceForTheModelBlocksTheStart() async {
        server.otherModels = [
            [
                "role": "metric_model", "name": "x/y", "current": ["token_source": "managed"],
                "choices": [["token_source": "byok", "byok_provider": "openai"]],
            ]
        ]
        let model = await opened()
        #expect(model.state.blockers == [.creditFails(role: "metric_model")])
        model.setPayment(.key(provider: "openai"), role: "metric_model")
        #expect(model.state.canStart)
    }

    @Test func aKeyThatFailsAtTheStartDoesNotBecomeCredit() async {
        let model = await opened()
        model.setPayment(.key(provider: "openai"), role: "reflection_model")
        server.keyWorks = false
        await model.start()
        #expect(model.state.notice == .problem(.keyFailed))
        #expect(model.state.payments["reflection_model"] == .key(provider: "openai"))
        #expect(model.state.blockers == [.keyFails(role: "reflection_model", provider: "openai")])
        await model.start()
        #expect(server.submits.count == 1)
        #expect(server.runs.isEmpty)
        // Only the person moves it to credit. The changed request has its own key.
        model.setPayment(.credit, role: "reflection_model")
        await model.start()
        #expect(model.state.startedRunID == "run-1")
        #expect(Set(keys).count == 2)
    }

    /// The key page deleted or tested a key while the review is open.
    @Test func aKeyThatIsDeletedBlocksTheStartAndNeverBecomesCredit() async {
        let model = await opened()
        model.setPayment(.key(provider: "openai"), role: "reflection_model")
        #expect(model.state.canStart)
        server.keyWorks = false
        await model.keysChanged()
        #expect(model.state.payments["reflection_model"] == .key(provider: "openai"))
        #expect(model.state.blockers == [.keyFails(role: "reflection_model", provider: "openai")])
        #expect(model.state.blockers[0].text.argument == "OpenAI")
        await model.start()
        #expect(server.submits.isEmpty)
        server.keyWorks = true
        await model.keysChanged()
        #expect(model.state.canStart)
    }

    @Test func eachKeyOfThePersonIsAChoiceOnlyWhenItCanPay() throws {
        func key(_ id: String, _ provider: String, _ status: String, off: Bool = false) -> String {
            #"{"id":"\#(id)","provider":"\#(provider)","label":null,"last4":"1234","status":"\#(status)","disabled":\#(off)}"#
        }
        let list = [
            key("off", "openai", "verified", off: true), key("a", "openai", "verified"),
            key("second", "openai", "verified"), key("b", "groq", "verified"), key("c", "google", "invalid"),
            key("d", "xai", "unverified"),
        ].joined(separator: ",")
        let keys = try JSONDecoder().decode(ProviderKeyList.self, from: Data(#"{"keys":[\#(list)]}"#.utf8)).keys
        let choices = [RunSetupPayment.credit, .key(provider: "openai"), .key(provider: "google")]
        let model = RunSetupModel(role: "reflection_model", name: "openai/x", payment: .credit, choices: choices)
        let all = RunSetupKeyChoice.all(keys: keys, for: model)
        #expect(all.map(\.id) == ["a", "b", "c", "d"])
        #expect(all.map(\.canPay) == [true, false, false, false])
        #expect(all[0].payment == .key(provider: "openai"))
    }

    @Test func aNewModelKeepsTheKeyOfTheOtherModel() async {
        let key: [String: Any] = ["token_source": "byok", "byok_provider": "openai"]
        server.otherModels = [
            ["role": "metric_model", "name": "openai/judge", "current": ["token_source": "managed"],
             "choices": [["token_source": "managed"], key]]
        ]
        let model = await opened()
        model.setPayment(.key(provider: "openai"), role: "metric_model")
        model.setPayment(.key(provider: "openai"), role: "reflection_model")
        await model.setModel(.init(name: "openai/gpt-mini", label: "GPT", payment: .credit))
        #expect(model.state.review?.models.map(\.isMain) == [true, false])
        #expect(model.state.payments == ["metric_model": .key(provider: "openai"), "reflection_model": .credit])
    }

    @Test func aKeyInTheSetupThatIsGoneBlocksTheStart() async {
        server.payment = ["token_source": "byok", "byok_provider": "gone"]
        let model = await opened()
        #expect(model.state.blockers == [.keyFails(role: "reflection_model", provider: "gone")])
    }

    @Test func anUnknownPaymentAsksThePerson() async {
        server.payment = ["token_source": "subscription"]
        let model = await opened()
        #expect(model.state.blockers == [.choosePayment(role: "reflection_model")])
        model.setPayment(.credit, role: "reflection_model")
        #expect(model.state.canStart)
    }

    // MARK: The choice in the next review of the chat

    private let openAIKey: [String: Any] = ["token_source": "byok", "byok_provider": "openai"]

    /// The setup closed and opened again, or the app started again.
    private func openedAgain(_ old: RunSetupReviewModel, pendingStart: RunSetupPendingStart? = nil) async
        -> RunSetupReviewModel
    {
        old.close()
        let model = model(pendingStart: pendingStart)
        await open(model)
        return model
    }

    /// A review where the person chose the key and a limit of 200.
    private func chosen() async -> RunSetupReviewModel {
        let model = await opened()
        model.setPayment(.key(provider: "openai"), role: "reflection_model")
        model.setLimit(cents: 200)
        return model
    }

    private func expectChoice(_ model: RunSetupReviewModel, sourceLocation: SourceLocation = #_sourceLocation) {
        #expect(
            model.state.payments["reflection_model"] == .key(provider: "openai"), sourceLocation: sourceLocation)
        #expect(model.state.limitCents == 200, sourceLocation: sourceLocation)
    }

    @Test func theNextReviewShowsThePayerAndTheLimitOfThePerson() async {
        let model = await openedAgain(await chosen())
        expectChoice(model)
        #expect(model.state.canStart)
    }

    @Test func aClearedLimitStaysCleared() async {
        let first = await opened()
        first.setLimit(cents: nil)
        let model = await openedAgain(first)
        #expect(model.state.blockers == [.limitMissing])
    }

    @Test func aRefusedRepeatAfterARestartDoesNotTurnTheKeyIntoCredit() async {
        let first = await chosen()
        server.intercept = { $0.target.contains("/submit") ? .error(503, "x") : nil }
        await first.start()
        let pending = first.state.pendingStart
        #expect(pending != nil)
        server.intercept = { _ in nil }
        server.keyWorks = false
        let model = await openedAgain(first, pendingStart: pending)
        await model.start()
        #expect(model.state.pendingStart == nil)
        expectChoice(model)
        #expect(model.state.blockers == [.keyFails(role: "reflection_model", provider: "openai")])
        await model.start()
        #expect(server.submits.count == 2)
        #expect(server.runs.isEmpty)
    }

    @Test func aRefusalWhileTheScreenIsClosedKeepsWhatThePersonStarted() async {
        // The person changed nothing: the payer and the limit are the ones of the setup.
        server.payment = openAIKey
        server.limit = 200
        let first = await opened()
        let gate = SetupGate()
        server.intercept = { request in
            guard request.target.contains("/submit") else { return nil }
            await gate.pass()
            return .error(400, "billing.byok_missing_connection")
        }
        let start = Task { await first.start() }
        await setupEventually("the start is on its way") { gate.isReached }
        first.close()
        gate.open()
        await start.value
        server.payment = ["token_source": "managed"]
        server.limit = 900
        expectChoice(await openedAgain(first))
    }

    @Test func aChangeByTheAgentKeepsThePayerAndDoesNotRaiseTheLimit() async {
        let first = await chosen()
        first.close()
        server.holder = nil
        server.agentWrites(model: "openai/gpt-mini", engine: "gepa", limit: 900)
        server.holder = nil
        let model = await openedAgain(first)
        #expect(model.state.review?.engine == "gepa")
        expectChoice(model)
        #expect(model.state.canStart)
    }

    /// The open page of the web app starts a new config on credit, also for the same model.
    @Test func aChangeOnTheWebPageKeepsThePayer() async {
        server.payment = openAIKey
        let first = await chosen()
        server.payment = ["token_source": "managed"]
        server.revision += 1
        await first.refresh()
        expectChoice(first)
        expectChoice(await openedAgain(first))
    }

    /// A phone's turn has its own lease id. The review is read-only until its end, and then it has the new setup.
    @Test func theAgentOfThisPhoneIsNotAnotherDevice() async {
        let first = await chosen()
        first.close()
        server.holder = nil
        server.agentWrites(model: "openai/gpt-large", limit: 900)
        let model = await openedAgain(first)
        #expect(model.state.lease == .agent)
        #expect(model.state.lease.text == RunSetupText("lease.agent"))
        #expect(!model.state.canStart)
        server.agentWrites(model: "openai/gpt-mini", engine: "gepa")
        server.holder = nil
        await nextLook()
        #expect(model.state.lease == .held)
        #expect(model.state.review?.engine == "gepa")
        #expect(model.state.review?.revision == server.revision)
        expectChoice(model)
        #expect(model.state.canStart)
    }

    @Test func aLaterKeyAndALowerLimitInTheSetupWin() async {
        let first = await opened()
        first.setPayment(.credit, role: "reflection_model")
        first.setLimit(cents: 500)
        server.payment = openAIKey
        server.limit = 200
        server.revision += 1
        expectChoice(await openedAgain(first))
    }

    @Test func anotherModelWithCreditAsksWhoPaysAfterAKey() async {
        let first = await chosen()
        server.model = "openai/gpt-large"
        server.revision += 1
        let model = await openedAgain(first)
        #expect(model.state.blockers == [.choosePayment(role: "reflection_model")])
        #expect(!model.state.canStart)
        // The answer for the new model does not change the one for the old model.
        model.setPayment(.credit, role: "reflection_model")
        #expect(model.state.canStart)
        server.model = "openai/gpt-mini"
        server.revision += 1
        expectChoice(await openedAgain(model))
    }

    @Test func anotherModelWithAKeyInTheSetupUsesThatKey() async {
        let first = await chosen()
        server.model = "openai/gpt-large"
        server.payment = openAIKey
        server.revision += 1
        expectChoice(await openedAgain(first))
    }

    @Test func aKeyThatIsDeletedMeanwhileBlocksTheNextReview() async {
        let first = await chosen()
        server.keyWorks = false
        let model = await openedAgain(first)
        expectChoice(model)
        #expect(model.state.blockers == [.keyFails(role: "reflection_model", provider: "openai")])
    }

    /// The setup got the model and its key, but the answer did not arrive. Then the agent wrote credit.
    @Test func theKeyOfANewModelStaysAfterALostAnswer() async {
        let first = await opened()
        server.losesReply = { $0.method == .put }
        await first.setModel(.init(name: "openai/gpt-large", label: "Large", payment: .key(provider: "openai")))
        #expect(server.model == "openai/gpt-large")
        server.losesReply = { _ in false }
        server.payment = ["token_source": "managed"]
        server.revision += 1
        let model = await openedAgain(first)
        #expect(model.state.payments["reflection_model"] == .key(provider: "openai"))
    }

    @Test func theChoiceEndsWithTheSetupAndAtTheSignOut() async {
        let ends: [() -> Void] = [
            { store.endSetup("chat-1") }, { store.removeAll() },
        ]
        for end in ends {
            let first = await chosen()
            end()
            let model = await openedAgain(first)
            #expect(model.state.payments["reflection_model"] == .credit)
            #expect(model.state.limitCents == 300)
            model.close()
        }
        let first = await chosen()
        server.hasSetup = false
        await first.refresh()
        #expect(first.state.phase == .noSetup)
        #expect(store.choices("chat-1") == RunSetupChoices())
    }

    // MARK: Engine and model

    @Test func aNewModelChangesOnlyItsFieldsInTheSetup() async throws {
        let model = await opened()
        model.setLimit(cents: 500)
        await model.setModel(.init(name: "anthropic/claude", label: "Claude", payment: .key(provider: "anthropic")))
        #expect(model.state.review?.revision == 4)
        #expect(model.state.review?.models.first?.name == "anthropic/claude")
        #expect(model.state.payments["reflection_model"] == .key(provider: "anthropic"))
        #expect(model.state.limitCents == 500)
        let put = server.sent("PUT /wizard/setup-draft")[0]
        #expect(query(put, "base_revision") == "3")
        #expect(query(put, "writer") == "phone-1")
        let body = try SetupJSON(data: put.body!)
        #expect(body["left_at"].int == 1_766_000_000_000)
        #expect(body["chat"]["id"].string == "c")
        #expect(body["values"]["skynet.wizard.screen.v1"].string == "task")
        let text = body["values"]["skynet.wizard.session.v1"].string!
        #expect(text.contains(#""shuffle":true"#) && text.contains(#""budgetUncapped":false"#))
        #expect(text.contains(#""rowCount":1"#) && text.contains(#""maxCostCents":null"#))
        let state = FakeSetupServer.wizardState(body)
        #expect(state["inputs"]["split"]["train"].value as? Double == 0.7)
        #expect(state["optimizer"]["choice"].string == "auto")
        #expect(state["optimizer"]["reflectionModel"].object?.count == 3)
        #expect(state["optimizer"]["followsDefaults"]["reflectionModel"].bool == false)
        #expect(state["optimizer"]["followsDefaults"]["taskModel"].bool == true)
    }

    @Test func anEngineChangeGivesANewReview() async {
        let model = await opened()
        await model.setEngine(.init(id: "gepa", label: "GEPA", isAvailable: false))
        #expect(server.sent("PUT /wizard/setup-draft").isEmpty)
        await model.setEngine(.init(id: "gepa", label: "GEPA", isAvailable: true))
        #expect(model.state.review?.engine == "gepa")
        #expect(model.state.canStart)
    }

    @Test func aChangeOnAnOldRevisionIsNotMade() async {
        let model = await opened()
        server.revision = 9
        await model.setEngine(.init(id: "gepa", label: "GEPA", isAvailable: true))
        #expect(model.state.notice == .setupChanged)
        #expect(model.state.review?.revision == 9)
        #expect(server.engine == "auto")
        #expect(server.sent("PUT /wizard/setup-draft").isEmpty)
    }

    @Test func aLostChangeShowsWhatTheServerHas() async {
        let model = await opened()
        server.losesReply = { $0.method == .put }
        await model.setEngine(.init(id: "gepa", label: "GEPA", isAvailable: true))
        #expect(model.state.notice == .changeUnconfirmed)
        #expect(model.state.review?.engine == "gepa")
    }

    @Test func theOptionsLeaveOutWhatThePhoneCannotSet() async {
        server.intercept = { request in
            switch request.target {
            case "/blackbox/engines":
                .ok([
                    "auto_available": true,
                    "engines": [
                        ["id": "gepa", "label": "GEPA", "available": true],
                        ["id": "shinka_evolve", "label": "ShinkaEvolve", "available": true],
                        ["id": "autoresearch", "label": "AutoResearch", "available": false],
                    ],
                ])
            case "/models":
                .ok([
                    "models": [
                        ["value": "openai/gpt", "label": "GPT", "available": true],
                        ["value": "x/off", "label": "Off", "available": false],
                    ]
                ])
            case "/billing/byok/models":
                .ok(["models": [["value": "gemini/pro", "label": "Pro", "provider": "gemini", "byok_provider": "google"]]])
            default: nil
            }
        }
        let model = model()
        await model.loadOptions()
        #expect(model.state.options?.engines.map(\.id) == ["auto", "gepa", "autoresearch"])
        #expect(model.state.options?.engines.map(\.isAvailable) == [true, true, false])
        #expect(model.state.options?.creditModels.map(\.name) == ["openai/gpt"])
        #expect(model.state.options?.creditModels.first?.payment.keyName == nil)
        #expect(model.state.options?.keyModels.first?.payment.keyName == "Google Gemini")
        #expect(
            model.state.options?.keyModels
                == [.init(name: "gemini/pro", label: "Pro", payment: .key(provider: "google"))])

        let answer = server.intercept
        server.intercept = { $0.target == "/billing/byok/models" ? .error(403, "phone.refused") : await answer($0) }
        await model.loadOptions()
        #expect(model.state.options?.keyModels == [])
        #expect(model.state.options?.engines.count == 3)
        #expect(model.state.optionsProblem == nil)
    }

    /// The person adds a key while the first list is still on its way.
    @Test func lateOptionsDoNotReplaceTheNewOnes() async {
        let gate = SetupGate()
        server.intercept = { request in
            func models(_ name: String) -> RunSetupResponse {
                .ok(["models": [["value": name, "label": "M", "provider": "gemini", "byok_provider": "google"]]])
            }
            switch request.target {
            case "/blackbox/engines": return .ok(["auto_available": true, "engines": [[String: Any]]()])
            case "/billing/byok/models":
                if gate.isReached { return models("new") }
                await gate.pass()
                return models("old")
            default: return .ok(["models": [[String: Any]]()])
            }
        }
        let model = model()
        let old = Task { await model.loadOptions() }
        await setupEventually("the old options are on their way") { gate.isReached }
        await model.loadOptions()
        gate.open()
        await old.value
        #expect(model.state.options?.keyModels.map(\.name) == ["new"])
    }

    // MARK: Start

    @Test func aDoubleSlideGivesOneRun() async {
        let model = await opened()
        async let first: Void = model.start()
        async let second: Void = model.start()
        _ = await (first, second)
        await model.start()
        #expect(server.submits.count == 1)
        #expect(model.state.startedRunID == "run-1")
        #expect(!model.state.canStart)
    }

    @Test func aLostReplyGivesOneRun() async {
        let model = await opened()
        server.losesReply = { $0.target.contains("/submit") }
        await model.start()
        #expect(model.state.notice == .startUnconfirmed)
        #expect(model.state.startedRunID == nil)
        #expect(!model.state.canChange)
        #expect(model.state.canStart)
        model.setLimit(cents: 900)
        model.dismissNotice()
        await model.refresh()
        await nextLook()
        #expect(model.state.notice == .startUnconfirmed)
        #expect(model.state.limitCents == 300)

        server.losesReply = { _ in false }
        await model.start()
        #expect(model.state.startedRunID == "run-1")
        #expect(server.runs.count == 1)
        #expect(server.submits.count == 2)
        #expect(server.submits[0] == server.submits[1])
    }

    @Test(arguments: [401, 403, 429, 500, 503])
    func anAnswerThatSaysNothingKeepsTheOpenStart(status: Int) async {
        let model = await opened()
        server.losesReply = { $0.target.contains("/submit") }
        await model.start()
        server.losesReply = { _ in false }
        server.intercept = { $0.target.contains("/submit") ? .error(status, "x") : nil }
        await model.start()
        #expect(model.state.notice == .startUnconfirmed)
        server.intercept = { _ in nil }
        await model.start()
        #expect(model.state.startedRunID == "run-1")
        #expect(server.runs.count == 1)
    }

    @Test(arguments: ["budget.pending", "wizard.setup_draft.submitting"])
    func aStartThatStillWorksOnTheServerStaysOpen(code: String) async {
        let model = await opened()
        server.intercept = { $0.target.contains("/submit") ? .error(409, code) : nil }
        await model.start()
        #expect(model.state.notice == .startUnconfirmed)
        server.intercept = { _ in nil }
        await model.start()
        #expect(model.state.startedRunID == "run-1")
        #expect(server.submits[0] == server.submits[1])
    }

    @Test func theAppCanEndBetweenTwoSends() async throws {
        let first = await opened()
        var kept: RunSetupPendingStart?
        first.onChange = { kept = $0.pendingStart }
        server.losesReply = { $0.target.contains("/submit") }
        await first.start()
        let data = try JSONEncoder().encode(#require(kept))
        server.losesReply = { _ in false }

        let second = model(pendingStart: try JSONDecoder().decode(RunSetupPendingStart.self, from: data))
        await open(second)
        #expect(second.state.notice == .startUnconfirmed)
        await second.start()
        #expect(second.state.startedRunID == "run-1")
        #expect(server.runs.count == 1)
        #expect(second.state.pendingStart == nil)
    }

    @Test func aChangedRevisionGoesBackToTheReview() async {
        let model = await opened()
        var again = 0
        model.onReviewAgain = { again += 1 }
        server.revision = 7
        await model.start()
        #expect(model.state.notice == .setupChanged)
        #expect(model.state.review?.revision == 7)
        #expect(again >= 1)
        #expect(model.state.startedRunID == nil)
        await model.start()
        #expect(model.state.startedRunID == "run-1")
        #expect(keys.count == 2)
        #expect(keys[0] != keys[1])
    }

    @Test func eachReviewHasItsOwnKey() async {
        let model = await opened()
        await model.refresh()
        server.balance = 0
        await model.start()
        server.balance = 1000
        await model.refresh()
        await model.start()
        #expect(keys.count == 2)
        #expect(Set(keys).count == 2)
        #expect(model.state.startedRunID == "run-1")
    }

    // MARK: Lease

    @Test(arguments: [("page-web", RunSetupLease.otherDevice), ("agent:turn", .agent)])
    func aLeaseOfAnotherClientMakesItReadOnly(holder: String, lease: RunSetupLease) async throws {
        server.holder = holder
        let model = await opened()
        #expect(model.state.lease == lease)
        #expect(model.state.phase == .ready)
        #expect(!model.state.canChange && !model.state.canStart)
        model.setLimit(cents: 1)
        await model.setEngine(.init(id: "gepa", label: "GEPA", isAvailable: true))
        await model.start()
        #expect(model.state.limitCents == 300)
        #expect(server.submits.isEmpty && server.sent("GET /wizard/setup-draft").isEmpty)
        let body = try SetupJSON(data: server.sent("POST /wizard/setup-draft/lock")[0].body!)
        #expect(body["take_over"].bool == nil)

        // The other client changed the setup before its lease ended.
        server.holder = nil
        server.revision = 8
        await nextLook()
        #expect(model.state.lease == .held)
        #expect(model.state.review?.revision == 8)
        #expect(model.state.canStart)
    }

    @Test func theLeaseIsRenewedUntilTheReviewCloses() async {
        let model = await opened()
        await nextLook()
        #expect(clock.sleeps == [10, 10])
        #expect(server.sent("GET /wizard/setup-draft/review").count == 1)
        model.close()
        clock.wake()
        for _ in 0..<20 { await Task.yield() }
        #expect(server.sent("POST /wizard/setup-draft/lock").count == 2)
        #expect(!model.state.canStart)
    }

    @Test func aLostLeaseIsFoundAtTheStart() async {
        let model = await opened()
        server.holder = "page-web"
        server.intercept = { $0.target.contains("/submit") ? .error(409, "wizard.setup_draft.locked") : nil }
        await model.start()
        #expect(model.state.notice == .problem(.openOnAnotherDevice))
        #expect(model.state.lease == .otherDevice)
        #expect(!model.state.canStart)
    }

    @Test func aReturnToTheAppReadsTheReviewAgain() async {
        let model = await opened()
        model.close()
        server.revision = 5
        await open(model)
        #expect(model.state.review?.revision == 5)
        #expect(model.state.canStart)
    }

    /// The server holds the setup under an id of its own while it checks the start.
    @Test func theStartOfThisPhoneIsNotAnotherDevice() async {
        let gate = SetupGate()
        server.intercept = { request in
            guard request.target.contains("/submit") else { return nil }
            await gate.pass()
            return .error(402, "billing.insufficient_funds")
        }
        let model = await opened()
        let start = Task { await model.start() }
        await setupEventually("the start is on its way") { gate.isReached }
        server.holder = "submit-1"
        await nextLook()
        #expect(model.state.lease == .held)
        server.holder = nil
        gate.open()
        await start.value
        #expect(model.state.lease == .held)
        #expect(!model.state.isStale)
    }

    @Test func aLateReviewDoesNotReplaceTheNewOne() async {
        let model = await opened()
        let gate = SetupGate()
        server.intercept = { request in
            guard request.target.contains("/review"), !gate.isReached else { return nil }
            await gate.pass()
            return .ok(["revision": 1, "goal": "old"])
        }
        let old = Task { await model.refresh() }
        await setupEventually("the old review is on its way") { gate.isReached }
        server.revision = 6
        await model.refresh()
        gate.open()
        await old.value
        #expect(model.state.review?.revision == 6)
        #expect(model.state.canStart)
    }
}
