# Slop audit, 2026-12-25

Base commit: `4b383f3c753ee5e65e0bc3172b6ce7249b1a02f7` (`stable/2026-12-25`).
This audit changed no code. It is a list of candidates, not a change plan.

## 1. Result

- The audit read 3,503 hand-written files, 1,266,833 lines. No folder is left over. Section 7 lists the files outside the audit.
- 2,564 findings survived the defence. Together they can remove about **41,175 lines** (3.3% of the lines read).
- 23,552 of these lines are in test files. 17,623 lines are in source files.
- Low risk: 32,896 lines. Medium risk: 8,004 lines. High risk: 275 lines.
- The audit also found 168 real bugs (3 high, 50 medium, 115 low). Section 6 lists them.
- Security problems are not in this file. The owner gets them on a private path.

Every line count is an estimate of lines that go away after the change. An agent counted each one from the file, and a script merged the ranges.
For copied logic, the count is the lines saved after a merge into one shared helper.

## 2. Method

1. Web search for real examples of slop. Section 3 has the catalog and its sources.
2. One reader for each group of files. Each reader read its files in full, not a sample. A script checked the read logs: every part of every file was opened.
3. Seven more readers looked for copies that cross folders. A script gave them exact clones and names with no reference.
4. A second agent tried to prove that each finding is needed. It checked config, entry points, build scripts, CI, routes, string names, stored data, the desktop app and docs.
5. A third agent tried again to refute three groups: findings of 20 lines or more, medium and high risk findings, and small findings that delete source or tests (dead code, old support, wrappers, abstractions, impossible cases, tests that cannot fail). It also checked the bugs.
6. A script merged the results. Each line counts one time. When two files are copies of each other, only one side counts.

| Step | Count |
| --- | ---: |
| Slop findings from the readers | 3,181 |
| Second agent: slop | 2,749 |
| Second agent: needed (removed from this report) | 303 |
| Second agent: not sure (removed from this report) | 129 |

| Third agent: finding stands | 1,396 |
| Third agent: refuted or not sure (removed from this report) | 27 |
| Third agent did not check (small, low-risk copies, repeated tests and comments) | 1,326 |
| Merged as the other side of the same copy | 55 |
| Merged because another finding covers the same lines | 37 |
| True, but no whole line goes away | 66 |
| **Findings in this report** | **2,564** |

## 3. Catalog of slop

| Type | What it is | Where the pattern is described |
| --- | --- | --- |
| Tests that cannot fail | The test checks its own mock, a constant, or a copy of the code | [2], [4] |
| Repeated tests | Many tests prove the same branch | [2] |
| Wrappers that only forward | A function that only calls one other function | [1] (one-use helpers) |
| Comments that repeat the code | The comment says what the next line does, or tells the change history | [1], [3] |
| Old support that nothing needs | Aliases, old formats and fallbacks with no user | [5] |
| Handling for impossible cases | Guards and catches for states that the types or callers exclude | [1], [2], [3] |
| Same logic written again | A new helper next to an old one that does the same work | [1], [2], [6] |
| Dead code | No caller, or only a test calls it | [1] |
| Too much abstraction | An interface with one implementation, an option that nobody sets | [3] |

Sources:

1. [Deslopping AI code, Anaconda](https://www.anaconda.com/blog/deslopping-ai-code)
2. [What makes AI-generated code slop, DEV Community](https://dev.to/d3lm/what-makes-ai-generated-code-slop-40on)
3. [The deslop skill, skills.sh](https://www.skills.sh/cursor/plugins/deslop)
4. [Are Coding Agents Generating Over-Mocked Tests? An Empirical Study, arXiv 2602.00409](https://arxiv.org/abs/2602.00409) (read as a search summary only)
5. [Persistent backwards compatibility insertion, issue mirror](https://claudeissues.com/issue/2488-persistent-backwards-compatibility-insertion-despite-user-rejection) (read as a search summary only)
6. [AI is eroding code quality, DevClass on the GitClear report](https://www.devclass.com/ai-ml/2025/02/20/ai-is-eroding-code-quality-states-new-in-depth-report/1626250) (read as a search summary only)

Repository rules changed the catalog. Backend docstrings are mandatory, so they are not slop. Applied migrations are not slop.

## 4. Slop by type, risk and place

### By type

| Type | Findings | Lines | Low risk | Medium risk | High risk |
| --- | ---: | ---: | ---: | ---: | ---: |
| Same logic written again | 1,205 | 19,240 | 15,974 | 3,106 | 160 |
| Dead code | 356 | 8,596 | 5,286 | 3,310 | 0 |
| Repeated tests | 476 | 6,590 | 6,093 | 497 | 0 |
| Tests that cannot fail | 119 | 2,226 | 2,089 | 137 | 0 |
| Old support that nothing needs | 94 | 1,570 | 897 | 558 | 115 |
| Too much abstraction | 105 | 1,382 | 1,066 | 316 | 0 |
| Wrappers that only forward | 79 | 809 | 751 | 58 | 0 |
| Handling for impossible cases | 85 | 457 | 435 | 22 | 0 |
| Comments that repeat the code | 11 | 200 | 200 | 0 | 0 |
| Other | 34 | 105 | 105 | 0 | 0 |
| **Total** | **2,564** | **41,175** | **32,896** | **8,004** | **275** |

### By place

| Folder | Findings | Lines | Largest type |
| --- | ---: | ---: | --- |
| `backend/core/service_gateway/optimization` | 267 | 5,947 | Dead code |
| `backend/core/api/tests` | 219 | 3,095 | Same logic written again |
| `frontend/src/features/agent-panel` | 161 | 2,727 | Same logic written again |
| `backend/core/worker/tests` | 111 | 2,066 | Same logic written again |
| `backend/core/billing/tests` | 121 | 1,926 | Same logic written again |
| `backend/core/storage/tests` | 71 | 1,858 | Same logic written again |
| `frontend/src/features/submit` | 120 | 1,780 | Same logic written again |
| `frontend/src/shared/ui` | 134 | 1,762 | Same logic written again |
| `backend/core/sandbox/tests` | 118 | 1,539 | Same logic written again |
| `backend/core/service_gateway/tests` | 117 | 1,524 | Same logic written again |
| `backend/core/billing` | 95 | 1,508 | Same logic written again |
| `backend/core/sandbox` | 16 | 1,026 | Dead code |
| `backend/core/sandbox/providers` | 77 | 980 | Same logic written again |
| `backend/core/worker` | 48 | 961 | Dead code |
| `backend/core/api/routers` | 78 | 828 | Same logic written again |
| `backend/core/local/tests` | 58 | 760 | Repeated tests |
| `backend/core/models/tests` | 17 | 723 | Tests that cannot fail |
| `frontend/src/features/settings` | 30 | 719 | Same logic written again |
| `backend/tests/unit` | 23 | 597 | Repeated tests |
| `backend/core/local/chat_providers` | 43 | 589 | Same logic written again |
| `frontend/src/features/artifacts` | 48 | 570 | Same logic written again |
| `infra/terraform/scripts` | 14 | 484 | Dead code |
| `backend/core/service_gateway/agents` | 33 | 466 | Same logic written again |
| `frontend/src/features/optimizations` | 35 | 417 | Same logic written again |
| `frontend/src/features/trajectory` | 22 | 411 | Same logic written again |
| `frontend/src/shared/lib` | 43 | 382 | Same logic written again |
| `backend/core/connectors` | 17 | 361 | Same logic written again |
| `backend/core/api` | 35 | 324 | Same logic written again |
| `backend/core/storage` | 30 | 319 | Same logic written again |
| `benchmarks/agent_bench/bench` | 22 | 269 | Same logic written again |
| `frontend/src/app` | 12 | 260 | Dead code |
| `frontend/src/features/connectors` | 19 | 250 | Same logic written again |
| `frontend/src/features/local-runtime` | 20 | 236 | Same logic written again |
| `backend/core/local` | 24 | 226 | Dead code |
| `frontend/src/features/experience` | 16 | 202 | Dead code |
| `frontend/src/features/dashboard` | 18 | 182 | Same logic written again |
| `backend/core` | 14 | 159 | Dead code |
| `frontend/src/features/local-usage` | 12 | 143 | Same logic written again |
| `frontend/src/app/chat` | 3 | 137 | Same logic written again |
| `backend/core/notifications/tests` | 9 | 134 | Repeated tests |
| `frontend/src/features/blog` | 5 | 131 | Dead code |
| `frontend/src/shared/layout` | 6 | 130 | Same logic written again |
| `backend/core/service_gateway` | 7 | 125 | Same logic written again |
| `frontend/src/features/sidebar` | 15 | 122 | Same logic written again |
| `infra/terraform/global` | 2 | 117 | Dead code |
| `frontend/src/features/billing` | 14 | 116 | Same logic written again |
| `backend/core/connectors/tests` | 9 | 115 | Repeated tests |
| `frontend/src/shared/types` | 6 | 107 | Old support that nothing needs |
| `frontend/src/features/docs` | 6 | 101 | Same logic written again |
| `backend/core/models` | 8 | 96 | Dead code |
| `backend/core/service_gateway/embedding_pipeline` | 5 | 80 | Same logic written again |
| `backend/core/registry/tests` | 6 | 74 | Repeated tests |
| `desktop/src/main` | 12 | 70 | Same logic written again |
| `backend/core/tests` | 6 | 64 | Repeated tests |
| `desktop/src/renderer` | 8 | 60 | Same logic written again |
| `backend/tests` | 2 | 60 | Dead code |
| `infra/terraform/modules` | 3 | 54 | Same logic written again |
| `frontend/src/features/downloads` | 4 | 47 | Same logic written again |
| `backend/core/notifications` | 5 | 45 | Too much abstraction |
| `frontend/src/features/datasets` | 6 | 42 | Same logic written again |
| `.dagger/modules/skynet-ci` | 2 | 40 | Dead code |
| `backend/core/service_gateway/artifacts` | 2 | 37 | Repeated tests |
| `scripts` | 5 | 34 | Same logic written again |
| `desktop/test` | 8 | 33 | Same logic written again |
| `frontend/src/features/legal` | 3 | 32 | Same logic written again |
| `backend/load_tests/lib` | 2 | 32 | Dead code |
| `backend/core/registry` | 2 | 31 | Wrappers that only forward |
| `backend/load_tests/scenarios` | 4 | 31 | Same logic written again |
| `frontend/src/app/artifacts` | 1 | 30 | Same logic written again |
| `frontend/src/app/datasets` | 1 | 30 | Same logic written again |
| `frontend/src/features/auth` | 1 | 30 | Same logic written again |
| `frontend/src/features/explore` | 5 | 28 | Same logic written again |
| `frontend/src` | 1 | 21 | Same logic written again |
| `frontend` | 3 | 18 | Dead code |
| `frontend/src/shared/providers` | 1 | 18 | Same logic written again |
| `frontend/src/app/oauth` | 2 | 17 | Same logic written again |
| `.agents/skills/skynet-test-accounts` | 1 | 14 | Tests that cannot fail |
| `.github/workflows` | 1 | 14 | Same logic written again |
| `backend/scripts` | 1 | 14 | Same logic written again |
| `desktop/src/preload` | 1 | 14 | Same logic written again |
| `frontend/src/features/notifications` | 3 | 13 | Repeated tests |
| `frontend/src/features/landing` | 1 | 13 | Same logic written again |
| `backend/core/service_gateway/datasets` | 3 | 11 | Handling for impossible cases |
| `frontend/src/app/desktop` | 1 | 5 | Same logic written again |
| `desktop/scripts` | 1 | 4 | Same logic written again |
| `frontend/src/app/download` | 1 | 4 | Same logic written again |
| `backend` | 1 | 3 | Other |
| `frontend/src/app/api` | 1 | 1 | Same logic written again |

### Risk of each group

- **Low risk.** The defender found no use, or the merge keeps the same behavior. The normal tests are enough.
- **Medium risk.** The code touches money, sharing, stored data, a sandbox provider or a planned feature. Read the reason first. Make one small change for each finding.
- **High risk.** Copies in billing adapters. Each vendor has small differences. Merge them only with the vendor tests, or leave them.

A test-only change can hide a lost check. Before you delete a repeated test, move its extra assertions into the test that stays.

## 5. Largest findings of each type

### Same logic written again

| Lines | Risk | Place | What | Why it can go |
| ---: | --- | --- | --- | --- |
| 150 | medium | `backend/core/sandbox/tests/test_provider_kata.py:38-380` | _spec, _flag_values, _parse_env, _find, _exec_cli, the fake exec process and the subprocess patch copy the Podman test fakes. | A diff shows about 293 lines in common with the Podman fake. Gates, deadlines and Docker error texts must stay as overrides. The same shared lines are counted in 282, so the savings are split. |
| 110 | medium | `backend/core/connectors/huggingface.py:59-338` | A second copy of the OAuth flow: TokenSet, _require_oauth, build_authorize_url, parse_state, _token_request, exchange_code, refresh_tokens and current_token. | Same PKCE, state, token and refresh flow as oauth.py, which admits the copy. Wrappers must keep hf_* codes that tests assert, the None result, and callers without an app argument. Count is an estimate. |
| 110 | low | `benchmarks/agent_bench/bench/fixtures.py:1097-1777` | Most seeded jobs hand-write a payload that repeats their own module, optimizer, column mapping, model and dataset id. Many also pass the default text/label column_mapping. | Fourteen non-blackbox payloads copy the job's own fields. Only the blackbox scorer payload is read. Derive in _jobs, not make_job, so submitted jobs and default None payloads stay unchanged. |
| 105 | low | `frontend/src/features/agent-panel/hooks/use-conversation-store.test.ts:33-498` | The first tests each write out the JSDOM globals, a Probe component, createRoot and often a seven-field row factory. | Nine or more tests repeat JSDOM, Probe, root and row that mountStore/listRow already provide. Two-store, web-switch, poll and pre-mount localStorage tests need options, so the saving includes that cost. Assertions stay. |
| 95 | low | `backend/core/service_gateway/optimization/blackbox/tests/test_tree_sandbox_lease.py:148-272` | The autouse lease teardown and the fake box, clock and provider repeat test_box_lease. | A diff shows the only differences are the _TICKERS cleanup and names around the block. Share one module; the autouse fixture must be imported in each file, and ticker cleanup is harmless when empty. |
| 85 | medium | `backend/core/service_gateway/dashboard.py:1363-1542` | _search_bm25 copies _search_lexical: scope, all filters, selected columns, paging, page query and result rows. | Scope, filters, columns, paging and rows equal _search_lexical. Match clause, relevance, order and search_type differ. The BM25 wrapper, its signature and docstring stay for the fallback, and the shared helper needs its own. |
| 85 | low | `frontend/src/features/agent-panel/hooks/use-chat-media.client.test.tsx:115-438` | Eight tests each declare the same latest/keep/Harness block and mount it by hand. Several also stub URL.revokeObjectURL by hand. | Eight tests repeat the Harness and mount block that mountDraft holds. Five map directly; three need a toast container option. afterEach already restores revokeObjectURL. Recount is about 85 lines net. |
| 85 | low | `backend/core/service_gateway/optimization/blackbox/tests/test_loop_tools.py:1508-1881` | Seven tests paste the same SimpleNamespace options and EngineContext over _DirBox, about 18 lines each. Only run_command, proposer_setup and list_files differ. | Seven options and context blocks differ only in entry, setup, list_files and proposer; the API key text does not matter. An extended _cost_ctx-style helper covers them. Keep every test and the list_files variants. |
| 85 | low | `backend/core/service_gateway/tests/test_generalist_agent.py:5290-5779` | The in-memory engine, stored chat c1 with one message, and fake _mcp_session block is copied in the browser, scratch, picked-folder and use_folder tests and in _linked_chat. | Seven copies of the engine, chat c1 and fake session, about 21 lines each, differ only in message and tool names. One helper of about 35 lines that returns the FeedbackTarget replaces them. |
| 80 | low | `backend/core/billing/tests/test_service.py:188-539` | Many tests repeat the 10-line 'with Session: add BillingCustomerModel, commit' block that the _seed_customer helper almost does. | Nine 10-line blocks and six shorter ones differ only in balance and grant. No test in the range asserts cus_u. The helper default must keep grant_remaining NULL. |
| 78 | low | `frontend/src/app/chat/cli-controls.client.test.tsx:14-95` | The whole jsdom bootstrap (globals, observers, matchMedia, scroll stubs, catalog) is a verbatim copy of the one in page.client.test.tsx. | Lines 14-95 are byte-identical to the twin. App modules load later by dynamic import, so a setup module imported first works. It must export dom and pageErrors. |
| 75 | low | `frontend/src/features/trajectory/components/ClimbChart.tsx:980-1075` | LayerFade, WinnerBadge, RingSwatch, LegendToggle and LegendDivider are copied from TrajectoryTree. | Bodies match except the tree's LayerFade aria-hidden and the hardcoded swatch color. The shared file needs imports, exports and the badge/track constants, so net saving is lower. aria-hidden also fits the climb. |
| 75 | medium | `frontend/src/features/trajectory/components/ClimbChart.tsx:236-402` | Resize observer, maximize scroll lock with Escape, wheel zoom, pinch and pointer-pan handlers are repeated. | Resize, scroll lock, wheel, pinch and pan code match TrajectoryTree. zoomAt, the fit effects and the pan clamp differ and stay per chart. Tree also prevents default on Escape. A shared hook with a clamp callback fits. |
| 73 | medium | `backend/core/local/chat_providers/fx.py:817-889` | The fx session copies _send, _request, _read_stdout, _read_stderr, plus _failure and _wait_exit at 1443-1461. | Same transport as acp, jsonrpc included, plus _failure and _wait_exit at 1443-1461. Only error class, text and one parameter name differ. Count is net of base-class hooks. |
| 73 | medium | `frontend/src/shared/ui/repo-files/diff-rows.ts:26-98` | The trajectory drawer has its own diffLines, diffWords and pairWordDiffs with two hand-written LCS tables, which repeat lcsDiff, diffLines, diffWords and diffRows here. | TrajectoryDrawer.tsx:1000-1110 repeats this LCS with the same tie-break. Keep its pairWordDiffs, which pairs unequal hunks, and adapt the word counts. The shared cap changes output for very large texts. |

### Dead code

| Lines | Risk | Place | What | Why it can go |
| ---: | --- | --- | --- | --- |
| 906 | medium | `backend/core/service_gateway/optimization/blackbox/harness_capture.py:1-906` | The whole module (HarnessCapture, snapshot_session, restore_session and helpers) has no production caller. | No production import. The _bridge_files shipping path that its shim docs name no longer exists, so it is a leftover. engine_loop comments still name it as a writer; confirm SKY-715 is abandoned. |
| 371 | low | `backend/core/storage/tests/conftest.py:1-371` | The storage FakeJobStore and its store fixture serve only test_jobstore_contract.py. Every other storage test module that uses a store fixture defines its own. | AST check shows only test_jobstore_contract.py uses this store fixture without its own; nothing else imports the fake. |
| 250 | medium | `backend/core/sandbox/limits.py:1-250` | The whole Redis slot limiter module (SlotLimiter, RedisSlotLimiter) has no production caller. | No production code builds a limiter or passes shared_limits; pool.py has only a type import. Remove the option, _shared_slot, tests and ty-baseline entries. This drops the planned SKY-431 cross-pod limit, so confirm with the owner. |
| 208 | medium | `backend/core/worker/scoped_relay.py:714-921` | model_forwarder, with _mcp_name, _service_path_safe, _forward_mcp and _close_gateway_stream, which only it uses. | No production caller: mailboxes use gateway.dispatch_guest/dispatch_route, and McpRelay checks service paths itself. Four test files use it, test_mcp_broker.py included; port scope and mailbox tests to dispatch_guest. |
| 183 | medium | `infra/terraform/scripts/image-key.sh:53-237` | Attribute hashing, context mode checks and _hash_image_key, which compute the tree- key. | No script, Terraform rule or doc reads tree- tags. Pinning does not need these checks, but build-push.sh uses IMAGE_KEY_TREE as a verified flag. Replace the flag and drop the matching key and lane tests. |
| 177 | medium | `backend/core/sandbox/metering.py:125-301` | LeaseExhaustedError and PoolLease (reserve, take, usage_factory, close, context manager) are used only by test_metering.py. | Only test_metering.py builds PoolLease. actors.py calls reserve_lease and release_slices directly and has its own LeaseExhaustedError. Keep usage_adapter. Check that budget lease edge cases keep tests elsewhere. |
| 167 | low | `backend/core/service_gateway/optimization/blackbox/shinka_runner.py:780-948` | usage_kind, usage_header and UsageLedger (client tagging, sync/async/embedding wrappers, counters) exist only for the retired sandbox transport. | install() runs only off stdio, which no launcher uses; the worker loop makes and bills model calls. Only runner tests use these names. Header constants and shinka_query, shinka_embedding imports go too. Overlaps 349. |
| 156 | medium | `backend/core/sandbox/pool.py:491-647` | The durable trial path (_trial_box, _return_interrupted, _finish_trial, _retry_wait) never runs in production. | The only production pool, workspace_scorer.py:170, passes no trials, and only tests build DurableTrials. Remove the trials branch in run() and the durable tests too. This drops the planned SKY-420 path. |
| 142 | low | `backend/core/api/routers/mcp_probe.py:1-142` | The whole POST /mcp/probe router has no caller: only app.py registers it (import and include_router, lines 170 and 1625). No frontend code or test uses it. | Only app.py lines 170 and 1625 reference it. No frontend, desktop, test, doc or agent tag uses the route or its models. Removable includes those two app.py lines. |
| 141 | medium | `backend/core/service_gateway/optimization/training_ground/registry.py:1-141` | Runtime bundle loader: load_bundle, bundle_path_for, version checks, cache, reset_cache, plus re-exports of tool_overlay symbols. | No caller of load_bundle, bundle_path_for or reset_cache, and nothing in the repo sets APP_BUNDLES_ROOT. First repoint hash_tool_schema imports in agents/generalist.py:103 and test_run_react.py:15 to tool_overlay. |
| 138 | low | `backend/core/service_gateway/optimization/tool_overlay.py:24-161` | BundleIncompatibleError, ToolSchemaDriftError, fresh_program_for_bundle and the description/name override helpers. | A repo-wide search finds no caller of fresh_program_for_bundle, only re-exports. The benchmark uses RetryingReActV2 directly, not this loader. Remove it with the registry and package re-exports. |
| 114 | medium | `backend/core/sandbox/hooks.py:1-114` | The box lifecycle hook system has no subscriber: production never adds a hook or passes hooks= to a pool. | The one production pool passes no hooks, and nothing outside tests calls hooks.add. Keep the pool's stray-cancel conversion. Pool limit and cancel tests observe through hooks, so they need rework. |
| 102 | low | `backend/core/worker/vercel_dspy.py:173-274` | Five per-feature image gates: _require_outcome_support, _require_file_proposer_support, _require_command_metric_support, _require_direction_support, _require_score_direction_support. | The probe returns only 44, and gates fire below 16 to 21. No other callers exist. The five calls, imports, message constants and protocol constants also go. Remove the item 492 tests together. |
| 101 | medium | `backend/core/service_gateway/optimization/blackbox/shinka_bundle.py:595-731` | RepoBundle.apply, open_files and write_patch apply a model's text answer to a bundle (changes_text and materialize between them stay). | write_patch's only caller is apply_bundle_patch, bypassed by install_agent_editor. changes_text and materialize must stay. Hidden-path refusal tests cover only this dead path. |
| 94 | low | `infra/terraform/scripts/image-key.sh:569-662` | find_fresh_by_key and its _image_reuse_warning helper, with an inline Python counter and lifecycle checks. | Only test-image-key.sh and test-aws-emulator.sh:156-157 call it. build-push.sh and deploy.sh never do. date_epoch stays in use by latest_cache_ref. Update both tests. |

### Repeated tests

| Lines | Risk | Place | What | Why it can go |
| ---: | --- | --- | --- | --- |
| 85 | medium | `backend/core/local/tests/test_chat_provider_codex.py:1861-1963` | Switch-off snapshot test: its text rows, approvals, argv and thread config repeat the text-events, approval round-trip and per-mode launch tests. The own=True axis writes a config.toml that the fake CLI never reads. | Rows, argv and approvals repeat other tests; neither adapter nor fake reads config.toml. Only this test checks exact thread/start equality and the approval args payload: move both first, or unexpected thread keys go unnoticed. |
| 77 | medium | `backend/core/worker/tests/test_step_recovery.py:2019-2095` | test_a_stale_sweep_leaves_alone_a_run_that_the_user_cancelled | The locked budget read in remote.py sees user_cancelled and returns before the count write, so the cap setup is never reached. Tests at 2098 and 2662 cover this cancel point and the lost-count path. |
| 74 | low | `backend/tests/unit/test_config.py:522-595` | Separate get_user_quota tests for default, admin, int override, null override and admin override. | The parametrized test at 611 covers default, admin, int, null and admin-with-override through the same variables. get_user_quota never reads admin names, so the casing case adds nothing. |
| 58 | low | `backend/core/service_gateway/optimization/blackbox/tests/test_repo_workspace.py:2383-2447` | A second _SnapshotRuntime fake plus two tests: candidate opens from the snapshot, and a failed snapshot falls back to a tar. | Tests at 385 and 603 cover both branches. Before removal, move the caplog check, a non-ServiceError snapshot failure and the snapshot_archive-is-None check there. No other test covers those details. |
| 56 | low | `backend/tests/unit/test_exceptions.py:90-161` | Individual ServiceError and ValidationError tests for status, code, message, details, subclass and raise/catch. | Parametrized tests cover status, code and details for both classes. Subclass and raise tests check Python only. Keep the two message tests, which no parametrized test covers. |
| 53 | low | `backend/core/api/tests/test_generalist_persistence.py:1834-1904` | Pi-turn stop test repeats the whole turn/source/stopped_context/wrapper scaffold of test_a_stopped_turn_stores_its_last_context_state; only one extra context_usage event differs. | Scaffold is identical apart from one context_usage event and the break condition. Merge only: the context_usage case guards its own regression and must stay as a parameter. The cancelled assertion holds for both. |
| 51 | low | `backend/core/service_gateway/tests/test_mcp_connector_tools.py:447-497` | Two reconnect-URL tests, for the refusal shape and the _codex_apps meta shape. | The link is always app-built, never server-given. The line 575 test runs both shapes, hosted and local, and asserts the same URL. The same message prefix is matched by the sign-in-code call test. |
| 51 | low | `backend/tests/unit/test_config.py:337-387` | One env-override test per field: port, CORS origins, admin usernames, max jobs, quota JSON. | The range holds four tests, not PORT. Later CORS, admin and quota tests set the same aliases, and the test at 597 sets MAX_JOBS_PER_USER. |
| 50 | low | `backend/core/worker/tests/test_hardening_runner.py:2320-2386` | The user-image refusal test copies the command-metric refusal test: same Gateway fake, patches, workspace and open call. Only the ascent.toml text and the error match differ. | Same scaffold as the test at 2252; only metric file, toml and match text differ. Keep the user-image case as a parameter, since it guards a separate refusal (SKY-737). |
| 49 | medium | `backend/core/service_gateway/optimization/blackbox/tests/test_gepa_engine.py:596-646` | Real-loop test that a step removing notes.txt gives no version. | Same seed files, binding and assertions as the parametrized test; the extra editable link.txt changes nothing. Add the row 'printf x >> answer.txt && rm notes.txt', False, because no other real-loop row covers deletion. |
| 46 | low | `backend/core/storage/tests/test_usage.py:258-303` | Five storage-items tests that cover only compute_user_storage_items. | All five test only compute_user_storage_items, which has no product caller. Category tests cover blank, order and owner scope separately. keep them while the endpoint exists. |
| 46 | medium | `backend/core/service_gateway/optimization/blackbox/tests/test_repo_scorer.py:4575-4623` | The two-parallel-calls MCP stage test repeats the three-parallel-calls test: overlap, distinct urls, redaction, 302 and call records. | Three-call test covers overlap, urls, redaction and 302. Only the usage_scope candidate seen from a pool thread (SKY-624) is new; move it there with an empty recorder candidate. Never delete alone. |
| 45 | low | `backend/core/local/tests/test_provider_background_tasks.py:333-377` | test_a_prompt_that_fails_after_the_turn_is_logged_once repeats test_a_prompt_that_fails_after_the_end_of_its_turn_is_logged_once. | Same providers, same stubbed steps, same prompt that queues TurnCompleted and then raises, same logged-once assertion as line 158. Session id, stop reason and patch method do not change the path. Count includes two blank lines. |
| 45 | low | `backend/core/service_gateway/tests/test_subagent_runs.py:425-469` | test_a_helper_of_a_chat_in_plan_mode_only_plans repeats two other tests. | The next test asserts the plan mode for the same patched case. test_subagent_rights.py runs the refusal through the same _tagged_turn for pi, muse and fx, and asserts that no child ran. |
| 45 | medium | `backend/core/connectors/tests/test_github_repo.py:706-806` | The GitLab submodule sign-in test repeats the GitHub test's setup, fake lookup, try/finally and assertions. | Body and assertions match the GitHub test; host, API field and lookup URL can be parameters. All GitLab cases, GitHub's tokenless case and both explanations must stay in the merged table. |

### Tests that cannot fail

| Lines | Risk | Place | What | Why it can go |
| ---: | --- | --- | --- | --- |
| 474 | low | `backend/core/storage/tests/test_jobstore_contract.py:1-517` | The whole contract suite runs only against FakeJobStore, an in-memory fake defined in the conftest next to it. No production store is exercised. | Every test runs FakeJobStore or synthetic classes, never a production store. test_remote_jobstore.py covers the same behaviors and protocol conformance on the real code. Nothing else imports this module. |
| 212 | low | `backend/core/models/tests/test_analytics.py:1-212` | Whole file builds Pydantic models that have no validators, then asserts the declared defaults or the values just passed in. | Models are fields and defaults only, with no validators. Every assertion echoes a default or a constructor argument. Real aggregation is tested in test_meta_and_analytics_routes.py. |
| 120 | medium | `backend/core/api/tests/test_app_exception_handlers.py:24-164` | The test copies the status map, _problem_response, _format_field and all four exception handlers, then every test in the file checks that copy. | Tests exercise only copied handlers; create_app() is never called and the copy lacks disk-full and CORS logic. Keep the probe routes and assertions, mounted on create_app() with the mocked store and worker as in test_app_integration. |
| 107 | low | `backend/core/models/tests/test_optimizations.py:143-249` | Default and round-trip tests for summary metrics, pagination, counts, cancel, delete, bulk and payload responses. | All of these models are plain fields with no validators. Tests assert defaults or constructor inputs. The coercion and recovery tests stay. About 11 more import lines can go. |
| 84 | low | `backend/tests/unit/test_config.py:84-177` | One test per Settings field repeats its default literal (threads, poll interval, dirs, host, port, pool). | These tests copy Field defaults and prove no logic. Quota tests still pin 100 jobs. Keep the DB pool defaults test (134-141), which sits inside the range. |
| 71 | low | `backend/core/api/tests/test_model_catalog.py:43-113` | Five tests build CatalogModel, CatalogProvider and ModelCatalogResponse, then read back the same defaults, values, empty lists and list order. | Six tests only read back Pydantic fields and defaults; no Skynet function runs. Correction: CatalogModel is still used later in the file, so only the CatalogProvider import goes. |
| 57 | low | `frontend/src/features/settings/components/optimization-defaults.test.tsx:1-57` | The only test asserts that a removed setting's id and message key are absent from the HTML. | Both asserted strings exist nowhere in product source (one key only in the generated catalog), so it cannot fail except on a render crash. Delete the optimization-defaults.render.test.ts spawner with it, or that test fails. |
| 55 | low | `backend/core/models/tests/test_health_models.py:1-55` | Five tests store values in HealthResponse and QueueStatusResponse and read the same values back. | Plain field containers; tests echo values. The app passes HEALTH_STATUS_OK explicitly, so the model default is not relied on. test_app_integration.py covers /health and /queue through the real app. |
| 43 | low | `backend/core/storage/tests/test_jobstore_contract.py:475-517` | Three tests check that isinstance on a runtime_checkable Protocol rejects empty or partial classes and accepts a full generated class. | Synthetic classes only prove Python's runtime_checkable behavior. Real conformance, and the decorator itself, are checked at test_remote_jobstore.py line 2452. Subset of 436; do not count the lines twice. |
| 41 | low | `backend/core/api/tests/test_local_mode.py:824-864` | Two proposer tests assert that stored proposer keys are a subset of BlackboxProposer.model_fields. | The payload is a BlackboxProposer dump with extra forbid, so the subset check always holds. Only the 201 can fail; other route tests cover it, and other tests build a custom harness proposer. |
| 38 | low | `backend/core/models/tests/test_dataset.py:19-64` | TargetColumnProfile, InputColumnProfile and DatasetProfile construction tests, apart from the negative unique_values test at 30-33. | Default and constructor echoes only. The negative unique_values test at 29-32 lies inside the range and must stay, so delete around it. |
| 37 | low | `backend/core/models/tests/test_dataset.py:120-156` | ProfileDatasetRequest and ProfileDatasetResponse tests echo constructor values and a None default. | Request and response tests echo seed, counts and a None default; no constraint is exercised. Remove the ColumnMapping, ProfileDatasetRequest and ProfileDatasetResponse imports that become unused. |
| 36 | low | `backend/core/models/tests/test_results.py:1-36` | LMStageStats defaults and an LMActivity model_dump/model_validate cycle. | LMStageStats and LMActivity are plain fields with no serializer or validator. The file has only these two tests, so the whole file can go. |
| 36 | low | `backend/core/worker/tests/test_worker_state.py:353-388` | test_get_next_job_remove_and_add_are_atomic starts its observer only after _get_next_job returned. | The observer starts after _get_next_job returns, so it cannot see lost atomicity. The engine now uses two lock blocks, so the claim is false. Earlier tests cover the end state. |
| 32 | low | `backend/core/models/tests/test_dataset.py:75-106` | DatasetProfile with nested targets and SplitPlan round trip assert the values just passed in. | Both tests read back the values they pass in. The real ge=0 checks at 67-72 and 109-117 are outside the range and stay. |

### Old support that nothing needs

| Lines | Risk | Place | What | Why it can go |
| ---: | --- | --- | --- | --- |
| 235 | low | `backend/core/worker/tests/test_vercel_dspy.py:187-421` | Tests that call the dead gates directly with protocols 12 to 20, plus five 'current image runs' tests that assert a gate message is absent. | Tests exercise gates that production cannot trigger, or assert an unreachable message is absent. _run_with_outcome has no other user. other tests cover full runs. |
| 115 | high | `backend/core/service_gateway/agents/steering.py:63-448` | SteerStore keeps a full second in-process implementation (five dicts, a lock, two purge helpers, and an engine-is-None branch in each of open_turn, post, take, mark_delivered, return_unread, withdraw). | get_job_store requires REMOTE_DB_URL and the router binds the engine, so only tests use the fallback. About nine test files build an unbound SteerStore, conftest unbinds the singleton, and some tests inspect _local; all need an engine. |
| 78 | low | `frontend/src/shared/types/api.ts:57-135` | Workflow graph wire types (WorkflowSpec plus 11 helper interfaces) for DSPy workflow runs. | Only WizardState.workflow uses WorkflowSpec, and its one writer checks just Array.isArray(nodes). Types vanish at runtime. Loosen that field to a record so the agent state echo stays unchanged. |
| 75 | medium | `backend/core/service_gateway/optimization/blackbox/sandbox.py:59-153` | About 30 self-aliased re-exports of sandbox_runtime names, three lines each, many private (_private_root_lock, _RELAY_ENDPOINT_ENVS, _LOCAL_KILLED_EXIT_CODE). | Production imports only current_sandbox_runtime through here; 17 names have no direct importer. Net saving is lower because about 25 test files need split imports. The parametrized re-export test goes; |
| 74 | medium | `backend/core/billing/tests/test_byok_routing_modes.py:660-743` | Four tests exercise a managed-first route followed by a fallback key, a candidate order the product no longer creates. | The vault always sets fallbacks=(), and the bridge adds the managed route after the keys, so managed-first with a later key is unreachable. Remove it together with the dispatcher's managed route-0 branch. |
| 50 | low | `backend/core/api/tests/test_remote_mcp_repo.py:497-546` | Three tests for the retired pre-SKY-746 contract and repository key names, with key names built from parts to hide them. | No code reads the retired keys. Drafts expire after 7 unchanged days and the rename is over three weeks old. The third test only checks FastMCP's own unknown-argument refusal, though no other test does. |
| 50 | medium | `backend/core/service_gateway/optimization/blackbox/tests/test_sandbox_runtime.py:28-117` | _MOVED_NAMES list, identity test per re-export, and the test that a patch on `sandbox` is forwarded to `sandbox_runtime`. | These tests only guard the re-export and patch shim. test_sandbox.py 401, 488 and 518 depend on the forwarding, so repoint them first. Keep the leaf checks between them and the re-exports still imported. |
| 48 | medium | `backend/core/billing/tests/test_byok_bridge.py:407-456` | A helper and three tests prove the retired allowed_models column is ignored by inject, attach, enforce and novelty. | No production code reads the column. Vault test 1080 covers resolve, run_keys and has_verified_connection with a stored list; routing-mode tests cover inject and attach routes. Only a real-vault novelty pass is lost. |
| 42 | medium | `backend/core/api/routers/optimizations/lifecycle.py:555-596` | POST /optimizations/{id}/retry can never succeed: every path raises 409, ending in _refuse_resubmission(). | Every path raises 409; no HTTP caller. Keep retry_wrong_status and retry_no_payload messages, which restart uses at 750-757. _refuse_resubmission also goes if clone goes. Public docs path and agent tool lists need edits. |
| 35 | low | `backend/core/api/routers/dataset_library.py:238-287` | _mapping_columns tolerates legacy list mappings, and _schema_from_run_payload maps run columns to roles. | The remaining caller passes {}, so the mapping and role code is dead. Keep column_order, an empty column_roles and the text kinds. |
| 33 | medium | `backend/core/api/routers/optimizations/lifecycle.py:522-554` | POST /optimizations/{id}/clone always ends in 409, yet declares a 201 status and CloneJobResponse and promises to 'queue N copies'. | Every path raises 409; no HTTP caller, only the agent tool. CloneJobResponse goes too. Edit app.py public paths, generalist.py lists and prompt, frontend tool maps, benchmark, and tests including test_budget_lifecycle:191. |
| 31 | medium | `backend/core/service_gateway/agents/mcp_connector_tools.py:340-372` | _hosted_kind and _hosted_preset infer a connection's kind and preset from its name and server URL, because the hosted list 'does not send it'. | McpConnectionResponse sends kind and preset, and hosted_link.mcp_connections passes rows through unchanged. Hosted must serve that version before the Mac app ships this. Test rows, including the evil-URL case, need kind and preset. |
| 29 | low | `backend/core/service_gateway/optimization/blackbox/tests/test_repo_constraints.py:107-135` | Two tests prove that the retired optimize.toml name is ignored. | No code reads the retired name, so it is any unrelated file, and the no-file test covers None. The tests only guard against someone re-adding a deliberately removed fallback. |
| 28 | low | `backend/core/service_gateway/optimization/blackbox/harness.py:40-78` | Block of `X as X` re-exports that keeps old names alive after the split into harnesses/ modules, including many private Pi, Prime, Codex and OpenCode names. | My AST scan agrees: 39 re-exports, 11 used by the module, importers or tests. The other 28 have no importer, attribute access or string patch. |
| 27 | low | `backend/tests/unit/test_cost_controls.py:167-193` | _HistoricalSubscriberStore and its test check that admission never calls has_pro_plan. | has_pro_plan exists only in this test. The cap asserts (active 1 allowed, active 2 blocked, limit 2) repeat the two tests above with the same settings. |

### Too much abstraction

| Lines | Risk | Place | What | Why it can go |
| ---: | --- | --- | --- | --- |
| 190 | medium | `backend/core/service_gateway/optimization/blackbox/workspace_scorer.py:39-309` | _SlotBox implements a fake SandboxEnvironment so SandboxPool can count threads for run_on_pool. | The only production caller passes workers=1 and Phase.RUN. Pool, fake box and score phase only add indirection. Keep context copies, stop on first error and BaseException passing; the pool-specific tests need rework. |
| 132 | low | `backend/core/sandbox/image_registry.py:126-258` | ImageRegistry Protocol repeats nine method signatures and docstrings for its single implementation, EcrRegistry. | EcrRegistry is the only implementation, and image_registry() already returns it. The protocol appears only in annotations. Test fakes go through Any, casts or ignores, or already lack protocol methods. |
| 65 | low | `frontend/src/features/agent-panel/components/Carousel.tsx:20-241` | Seven optional props (title, bodyClassName, dotTone, jumpIndices, followJumps, framed, className) and their long docs; fluid is a flag every caller turns on. | Both Carousel render sites pass only items, itemKey, renderItem, fluid and ariaLabel. Count includes prop docs, destructuring, follow-jump effect and dead branches through line 241. Keep ariaLabel and CarouselNav. |
| 45 | medium | `backend/core/service_gateway/optimization/blackbox/service.py:234-289` | JobSpec and job_spec_from_payload copy BlackboxRunRequest field by field so that a second 'unified (wizard v2)' request can share the plumbing. | One mapper from one request type; context is never filled or read. scorer_token_source and optimizer_name must be derived inline. Six test calls use the mapper, one with dataclasses.replace on target. |
| 32 | low | `frontend/src/features/agent-panel/hooks/use-generalist-agent.ts:848-883` | callbacksRef lists the same seven callbacks four times: in the type, the initial value, the effect body and the effect deps. | All seven readers use callbacksRef.current.&lt;name> with plain args fields. useRef(args) plus an effect that stores args has the same commit timing and no stale value. |
| 31 | low | `frontend/src/shared/ui/role-pill.tsx:1-33` | RolePill supports input, output and ignore tones plus className, but its only caller is DatasetEditorView with role="output". | One caller, DatasetEditorView:1079, with role output and no className. Input and ignore tones have no user. An inline span with the merged classes replaces the whole file and its import. |
| 28 | low | `backend/core/service_gateway/optimization/blackbox/tests/test_gepa_engine.py:107-148` | _InFlightScorer: condition variable, overlap limit, wait timeout and an unread calls counter, used by one test. | Only one test uses it. The caller-thread set already excludes overlap, and calls is never read. Keep a small closure that records thread ids. |
| 28 | low | `backend/core/service_gateway/optimization/blackbox/repo_services.py:22-64` | RolePlan, record() and plan_role() exist only so plan_roles() can build a small dict. | repo_staging uses only plan_roles, which always replaces allowed_hosts. Keep RoleRelayError. Two tests in test_repo_services.py call plan_role and must switch to plan_roles or role fields. |
| 27 | low | `backend/core/notifications/dispatch.py:172-198` | _notify repeats all nine parameters and the docstring of notify, and only notify calls it inside a try block. | Only notify calls it, and no test patches it. The body moves into the existing try block with the same behavior. The saving is the repeated signature and docstring. |
| 24 | low | `backend/core/local/chat_providers/pi.py:1063-1086` | _is_list and _is_dict are documented functions that only call isinstance, used solely as the shape argument of _rpiv_decoded. | Only four uses, all as the shape argument in rpiv_question; no test reference. Pass list or dict and call isinstance. The Callable import then becomes unused, so edit that import line. Count includes two blank lines. |
| 22 | low | `frontend/src/shared/ui/agent/media-attachments.tsx:78-101` | MediaIconsContext, IconSlot and SlotIcon let 'a host swap in its own set' of icons. | No Provider exists anywhere and nothing imports the exported context. All seven reads get the default. Play and Pause need weight="fill" kept, including where an icon is picked by state. |
| 22 | low | `backend/tests/mocks.py:12-58` | registry/app override parameters and two one-line MagicMock factories. | test_main_importable.py is the only importer and always passes no arguments. The overrides, None checks and two factories are unused flexibility. Keep the four patches and the module reset. |
| 20 | low | `backend/core/service_gateway/optimization/blackbox/scorer.py:25-44` | JobScorer protocol with a usage ledger and close() for one implementation, RemoteScorer. | Protocol only annotates service.py:1206 and one test helper; run_job already takes Any. RemoteScorer is the sole implementation. Remove only the protocol; tests still exercise the close handler. |
| 20 | medium | `frontend/src/features/local-runtime/lib/add-provider.ts:61-87` | resolveWizardNavigation is a generic clamp-and-prerequisite navigator with a tagged union for a fixed two-step wizard. | The only caller always passes two steps and prerequisite 0. An inline check in navigate() does the same. The blocked rule must stay, and its only test needs a component-level replacement. |
| 18 | low | `backend/core/worker/continuous.py:622-640` | _cycle_payload copies the request, then forwards to _repo_cycle_payload, its only callee and that function's only caller. | The inner function has only this caller. Merge by moving the scrub-and-copy line inward. Keep the name _cycle_payload, because test_run_deadline_override.py:199 calls it. |

### Wrappers that only forward

| Lines | Risk | Place | What | Why it can go |
| ---: | --- | --- | --- | --- |
| 40 | medium | `backend/core/worker/actors.py:235-276` | Workspace.start_run repeats Run.__init__'s nine parameters and docs, and only forwards them, with one Decimal conversion. | Pure forwarder plus Decimal(str()). Only loop_host.py:804 calls it in production. But about fourteen test and load-test sites use it, some with int or str chunks, so churn is large. |
| 29 | low | `backend/core/billing/hf_sandbox_usage.py:494-522` | HfSandboxUsage.confirm, extend and settle only forward to the reservation; extend forwards to a method that always raises. | PoolLease calls only quote and reserve; bridge.py only checks that the adapter exists. Only test_extend_is_refused calls a forward; point it at the reservation. Shrink the ProviderUsage protocol for all providers together. |
| 29 | low | `backend/core/billing/hyperbrowser_usage.py:444-472` | HyperbrowserUsage.confirm, extend and settle only forward to the reservation; extend forwards to a method that always raises. | No production code calls these forwards; the provider uses the reservation. Only test_extend_is_refused uses USAGE.extend. The protocol must shrink too. |
| 29 | low | `backend/core/billing/kernel_usage.py:492-520` | KernelUsage.confirm, extend and settle only forward to the reservation. | No production caller. About a dozen calls in test_kernel_usage.py must move to the reservation methods, which stay covered. The protocol must shrink too. |
| 28 | low | `backend/core/registry/resolvers.py:171-198` | _wrap_callable wraps the target in an empty functools.partial and copies its metadata and signature back onto it. | The partial binds nothing. Production only calls the factory with keywords (workflow.py) or registers it (service_builder.py). Only test_resolvers.py reads .func; update that test and drop three wrapper tests. |
| 26 | low | `backend/core/billing/daytona_usage.py:524-549` | DaytonaUsage.confirm, extend and settle only call the same operation on the reservation passed in. | No production code or Daytona test calls these three on USAGE; daytona.py calls the reservation. PoolLease uses only quote. Remove the methods from the ProviderUsage protocol too, so the contract stays true. |
| 26 | low | `backend/core/billing/e2b_usage.py:341-366` | E2BUsage.confirm, extend and settle only forward to the reservation. | e2b.py calls confirm, extend and settle on the reservation. Only test_e2b_usage.py uses these forwards, in about 15 calls that change to reservation calls one for one. Shrink the ProviderUsage protocol too. |
| 26 | low | `backend/core/billing/langsmith_usage.py:388-413` | LangSmithUsage.confirm, extend and settle only forward to the reservation. | No production caller; the provider docstring says it never extends. Four calls in test_langsmith_usage.py must move to the reservation. The protocol must shrink too. |
| 22 | low | `frontend/src/features/optimizations/components/ConfigTab.tsx:1-27` | ConfigTab only forwards job, source and payload.payload to BlackboxConfigCard. | Pure forwarder with one caller (OptimizationDetailView:1330) and one test. The payload default and cast must move to the caller, about 5 lines. |
| 17 | low | `backend/core/service_gateway/optimization/blackbox/repo_workspace.py:627-643` | _release_failed only calls BoxSession(source, session).release_failed(what), and only a test calls it. | Duplicate of 1252; count once. One-line delegate with no production caller; its docstring says so. Keep the budget-error test on BoxSession directly. |
| 17 | low | `frontend/src/shared/ui/agent/fork-button.tsx:5-34` | ForkButton wraps an icon Button in its own TooltipProvider, Tooltip, Trigger and Content that show the aria-label. | Button size icon-xs adds its own provider and aria-label tooltip. Radix default side is top. The fork tooltip test still passes. Only the explicit dir on the portal content goes. |
| 15 | low | `backend/core/api/agent_engine.py:22-36` | engine_agent_model returns model unchanged; job_store and username are documented as unused. | Identity function with two callers (one through asyncio.to_thread). About ten monkeypatch stubs and identity assertions in several test files must change together, or setattr raises. Keep the router-refusal assertions. |
| 15 | low | `backend/core/billing/protected_execution.py:49-63` | trusted_user_image only returns in_repository(image, repository). | Pure forward to in_repository, already imported, with one production caller at line 217. 15 lines plus two blanks. Update the test at 349 and SANDBOX_RUNTIME.md line 93. |
| 15 | medium | `frontend/src/features/submit/lib/engine-contract.ts:4-18` | `usesNativeProposer` checks a set that lists every `OptimizerChoice`. | Always true: the set holds all five choices, resolveOptimizer is identity, and stored choices are sanitized. ModelsSection branches, optimizer-options and repo-run.test.ts:172 need edits; keep the SKY-1118 comment's reason. |
| 14 | low | `backend/core/api/openrouter_byok.py:37-50` | own_openrouter_key only returns _verified_secret(engine, username, model); the private helper has no other caller. | _verified_secret has one caller and no test reference. The public function has the same signature and a fuller docstring, so it can hold the body. |

### Handling for impossible cases

| Lines | Risk | Place | What | Why it can go |
| ---: | --- | --- | --- | --- |
| 26 | low | `backend/core/service_gateway/optimization/blackbox/native_engines.py:283-318` | ProposerFailedError, raise_if_failed and the outcome fields is_error, killed, returncode and stderr_tail. | All three production outcomes set is_error and killed False, so the raise cannot fire. Failed rounds continue by design (SKY-1170). Keep the dataclass with session_id, cost_usd and budget_exhausted; update tests. |
| 21 | low | `backend/core/worker/tests/test_engine_lifecycle.py:538-558` | The test replaces settings with a fake whose cancel_poll_interval is 'not-a-float' to reach the ValueError fallback. | Settings types the field as float with ge=0.1 and le=10, so float(str(x)) cannot raise. Only this fake reaches the fallback. Remove it together with engine.py's except branch. |
| 20 | low | `backend/core/api/observability.py:65-89` | Import fallbacks for python-json-logger, prometheus-fastapi-instrumentator and prometheus-client, including an old module path. | All three packages are required in pyproject and pinned in requirements.txt. No test sets the names to None; one test skips on them. The None branches at 109, 211 and 269 can go too. |
| 17 | low | `backend/core/conftest.py:51-68` | _load_test_durations checks names, bools, overflow, infinity and negatives entry by entry, then prints a pluralized warning. | The committed file holds 561 floats, all non-negative, written by this conftest. Keep the JSON-error and dict checks and return values. The math and sys imports also go. test_invalid_duration_entries_are_skipped_once must go too. |
| 12 | low | `backend/core/service_gateway/optimization/trajectory.py:128-139` | capture_proposal_prompts branches for a non-GEPA optimizer name and for a missing gepa proposer. | The only production caller passes the GEPA constant. gepa is pinned to a commit and upstream.py imports it unguarded, so neither branch runs. Update the no-op test in tests/unit/test_trajectory.py. |
| 12 | low | `frontend/src/features/trajectory/lib/layout.ts:96-113` | Null check on `lowest`, then a second empty-layout return when `roots.length === 0`. | Empty candidates return early and byId holds every candidate, so the fallback always pushes a root. Lines 103-113 cannot run. Keep the lowest-id fallback for malformed payloads. |
| 12 | low | `backend/core/i18n.py:82-115` | isinstance and .get fallbacks for missing or wrongly typed terms, messages and backend.sampleDatasets sections. | The shipped he.json holds all three sections as dicts, and no test supplies a malformed catalog. Direct indexing replaces the guards. Per-key fallbacks in term and t stay. |
| 11 | low | `backend/core/service_gateway/optimization/data.py:241-251` | _is_signature_field tries isinstance against dspy.InputField/OutputField, swallows TypeError, then checks a __dspy_field_type attribute. | Installed DSPy defines InputField and OutputField as functions returning pydantic.Field, with the marker in json_schema_extra. Only the synthetic test at test_data.py:189 uses the attribute marker; delete it too. |
| 10 | low | `frontend/src/features/experience/components/ExperienceLevelControl.tsx:29-81` | Private ExperienceLevelSwitch reads the context again and has its own null guard; its doc comment repeats the parent's. | The single parent already returns null without the context, so the second read and guard are unreachable. Inlining Segmented into the parent removes the wrapper, its doc comment and the guard. |
| 9 | low | `backend/core/worker/repo_staging.py:2115-2123` | The _NOT_IMAGE_ERRORS tuple exists only for the two redundant early re-raise handlers. | Used only by the two handlers at 2928 and 3050, both redundant. Remove together with 1353 and 1354, then drop imports that become unused. |
| 9 | medium | `backend/core/api/routers/submissions.py:980-990` | submit_repo_payload handles verified is None (validate_blackbox_payload, ServiceError) and payload.seed is None. | Unreachable in production: budget id and seed are always set earlier. test_repo_submit's test_scorer_that_does_not_load_is_a_400 exercises only this dead branch and must go or move; make_client stubs need new values. |
| 9 | low | `backend/core/service_gateway/optimization/blackbox/tests/test_sandbox.py:57-288` | _SDK_PRESENT and _needs_sdk skip tests when the Vercel SDK is missing; also the skip branch at 255-256. | vercel-sandbox is a declared dependency and several sibling tests import it unconditionally, so the skip never fires. Keep the production fallback and the sdk_present=False case. |
| 8 | low | `backend/core/billing/hf_sandbox_usage.py:107-114` | _usd checks the snapshot's provider and catches missing keys. | Both callers pass a snapshot built by quote_hf_sandbox with all keys; no test reaches the error. Saves 5 code lines and 3 docstring Raises lines. |
| 8 | low | `backend/tests/unit/test_cost_controls.py:96-103` | Test for a job store without count_users. | get_job_store returns only RemoteDBJobStore, which defines count_users at remote.py:4430. The test pins an unreachable skip. Removing the getattr fallback itself is a separate change that may affect test doubles. |
| 8 | low | `backend/tests/unit/test_cost_controls.py:159-166` | Test for a job store without count_jobs_by_status, using the empty _NoCounterStore. | RemoteDBJobStore defines count_jobs_by_status, so production never reaches the skip. Count is 8 lines plus the _NoCounterStore class and its blanks, which go once 1372 is also removed. |

### Comments that repeat the code

| Lines | Risk | Place | What | Why it can go |
| ---: | --- | --- | --- | --- |
| 127 | low | `backend/core/worker/sandbox_protocol.py:13-142` | A 130-line changelog of protocols 13 to 44 sits above READABLE_PROTOCOLS. | Nothing parses the comments, and only protocol 44 is readable. The feature constants below keep their own comments. Keep about three lines that say older images must be rebuilt; git history holds the rest. |
| 18 | low | `backend/core/worker/tests/test_sandbox_image_wire.py:39-58` | A twenty-line changelog of what each older image protocol did sits inside a test that only pins 44. | sandbox_protocol.py records the same per-protocol notes, and only 44 is readable. Keep the first sentence that says a bump must decide again. |
| 15 | low | `backend/core/worker/tests/test_engine_lifecycle.py:1-16` | The module docstring inventories the tested methods and says 'skipped by the prior agent'. | One summary line is enough for the required module docstring. The inventory is stale: start() is called at lines 468 and 568 although the docstring says it is not tested. |
| 12 | low | `frontend/src/features/experience/lib/intake.ts:109-324` | Four three-line section banners: interview agenda, interviewer's profile, resumable draft, language switch. | Four pure section banners (109-111, 149-151, 191-193, 322-324); no tool reads them and the interviewer is gone. |
| 8 | low | `benchmarks/agent_bench/bench/fixtures.py:219-960` | Nine '# --- Section ---' banners label the function below them. | Eight banners only label sections. The banner at line 47 states that the samples are the real bundled ones, so keep it. The repo comment rule formally covers backend/ only. |
| 5 | low | `frontend/src/app/globals.css:1660-1664` | "STATUS PILLS" banner and comment with no rule below. Similar orphans: Splash screen (1008), sidebar indicator "now handled by Motion" (1333), merged orbs and spotlight glow (1421-1423). | The banner and comment have no rule below; the next line starts another section. The other cited comments at 1008, 1333, 1421 and 1423 are also orphans. |
| 4 | low | `backend/core/api/app.py:3-15` | Module docstring narrates a past refactor: "now contains only" and "Every other route has been extracted". | Refactor history and an inaccurate 'only' claim. Extraction rules now live in docs/agents/refactoring.md. A module docstring is mandatory, so keep summary and list; drop lines 12-15. |
| 3 | low | `backend/core/api/tests/test_quota.py:3-5` | Module docstring narrates the rewrite of a removed core.job_quota_overrides suite. | The text is change history about a removed module; the summary line meets the module docstring rule. |
| 3 | low | `backend/core/local/tests/test_local_mcp.py:1132-1134` | Section banner '# Review fixes' names the change history. Other bare banners are at 377, 466, 650, 712, 1009 and 1510. | The banner only labels a section by change history. AGENTS.md says to delete such comments, and no tool reads it. |
| 3 | low | `frontend/src/features/agent-panel/lib/tool-meta.ts:555-560` | DEFAULT_META comment narrates the past bug: 'used to mis-render every finished read-only call ... (see PER-?? screenshots)'. | The past-bug narration and the 'PER-??' placeholder give no usable reference. Keep a short reason why the default icon is a check mark. |
| 2 | low | `backend/core/api/routers/optimizations/_local.py:73-76` | The comment narrates an old change: the previous per-row COUNT round trips were pure redundancy. | The note that list_jobs already aggregates the counts explains why no count query is here, so keep it. Only the text about the previous COUNT round trips is history. |

### Other

| Lines | Risk | Place | What | Why it can go |
| ---: | --- | --- | --- | --- |
| 18 | low | `frontend/src/features/dashboard/components/AnalyticsTabSkeleton.tsx:176-259` | Bare div wrappers with no class or props surround the whole body and every section. | Eight bare div pairs plus the outer pair have no class or props. AnalyticsSection renders a Card, so it can take space-y-6 directly. No layout effect found. |
| 6 | low | `backend/core/api/routers/artifacts.py:140-146` | `_version` copies five fields by hand from a dataclass with the same five field names. | ArtifactVersionRecord is a dataclass with exactly the same five fields as the response. asdict is already imported and used the same way in list_artifacts at line 350. |
| 6 | low | `frontend/src/features/agent-panel/hooks/use-generalist-agent.ts:2646-2654` | activateConversation searches sessions with a mutable `found`, a break and a second `key` alias. discardConversation repeats the same id search by loop. | A plain first-match search by conversationId. Line 2692 does the same lookup with find. Behavior is equal if the session's own key is used. |
| 6 | low | `infra/terraform/scripts/image-key.sh:364-387` | Three calls pass "$(printf '%s' "${IMAGE_KNOWN_STAGES:-}")" to _is_stage. | The subshell only strips a trailing newline, and _is_stage wraps the list in newlines anyway. image_inputs always sets the variable. Only an invalid empty --from= could differ. Three calls each shrink from three lines to one. |
| 5 | low | `backend/core/service_gateway/optimization/blackbox/tests/test_repo_workspace.py:2080-2086` | The test catches BaseException into a list and then asserts that the list is empty. | The source raises only RuntimeError, so a direct call would fail the test itself. The list, try/except and empty-list assert add nothing; the with block and call must stay. |
| 4 | low | `frontend/src/features/connectors/components/local-mcp-servers.client.test.tsx:71-74` | customElements, HTMLStyleElement, ShadowRoot and SVGElement are assigned to globalThis a second time. | Lines 30-33 already assign the same four dom.window values to globalThis, and nothing changes them in between. Only matchMedia is new here. |
| 4 | low | `frontend/src/shared/lib/api.ts:1799-1803` | getUsage has two stacked doc blocks; the first one is an orphan. | The first doc block is detached and overlaps the second. The ISO-8601 format and 30-day default need about one line in the second block, so the net saving is 4, not 5. |
| 4 | low | `frontend/src/features/agent-panel/hooks/use-generalist-agent.ts:2295-2302` | retry finds the last user message with a manual reverse for-loop and a mutable index. | The loop equals findLastIndex with the same condition, and the file already uses findLastIndex at 560 and 578. The BACKGROUND_WAKE comment must stay. |
| 4 | low | `frontend/src/features/trajectory/lib/extract-events.test.ts:31-40` | The expected array contains a candidate_rejected row that the test then filters out with `.filter(lane === 1)`, followed by a length assertion. | The filter always drops the candidate_rejected row, and deepEqual already fixes the length at three. The test itself is needed; only the noise goes. |
| 3 | low | `backend/docker-compose.yml:48-50` | networks.default.driver: bridge | Compose creates a default network with the bridge driver on a single host anyway. No service names a network, and the load-test compose file declares its own. |
| 3 | low | `frontend/src/features/settings/components/SettingsModal.tsx:1001-1003` | An sr-only span repeats the text that the button already carries in aria-label. | The button has aria-label with the same message key, which overrides content for the accessible name. The icon is aria-hidden and the tooltip has its own text. No use found. |
| 3 | low | `frontend/src/features/submit/agentic-ide/review/pycharm-match.ts:430-432` | The doc comment for arrange() sits above compareRecency, a later insertion, so it documents the wrong function. | The comment describes arrange but sits on compareRecency; keep it and move it. The comparator has one use, and a.used - b.used works there because NaN from two Infinity values falls through \|\|. |
| 3 | low | `frontend/src/shared/lib/terms.ts:5-8` | Header says UI strings live in hand-edited `frontend/src/features/&lt;name>/messages.ts` slice files. | No features/*/messages.ts file exists; UI strings come from i18n/locales/ui/*.json through the generator. The comment is wrong. Keep the TERMS source sentence and correct the rest. |
| 3 | low | `backend/core/api/tests/test_generalist_persistence.py:3531-3535` | test_sees_images_follows_the_catalog parametrizes (vision, expected) where expected always equals vision. | expected equals vision in both cases. Parametrizing vision alone keeps both checks. |
| 3 | low | `backend/core/storage/tests/test_step_log_store.py:658-665` | try / except StepFenceError: pass / else: pytest.fail / finally is a hand-written pytest.raises. | pytest.raises inside try/finally has the same behavior and still joins the flusher; only the custom failure message goes. |

## 6. Real bugs

These are functional bugs. Agents found them by reading, not by running the code.
"Checks" is the number of independent agents that confirmed the bug after the first reader. Write a failing test before each fix.

### High

- `backend/core/billing/service.py:2040` (checks: 2). _on_checkout_completed reads the wallet row without FOR UPDATE, then writes an absolute balance. Every other balance writer in this file locks the row.
  Scenario: Balance is 1000. The webhook reads 1000; a concurrent debit_run locks, charges 400 and commits 600. The webhook then writes 1000 plus the top-up, so the 400-cent debit is lost.
- `backend/core/service_gateway/embedding_pipeline/core.py:307` (checks: 2). The owner is charged for the LLM job summary before the embedding is encoded, and a failed encode saves nothing, so each retry charges again.
  Scenario: The embedding API is down or the user's embedding cap is reached, so encode returns None. Every sweeper pass runs and bills a new summary for the same job.
- `frontend/src/features/datasets/components/DatasetEditorView.tsx:321` (checks: 2). The load effect depends on the backend token value, so each token rotation reloads the rows and overwrites unsaved local edits.
  Scenario: SessionProvider refetches every 300 s and mints a new token. If a save is failing or still debounced then, getDatasetRows replaces state with server rows; the next save persists the old rows and the edits are lost.

### Medium

- `backend/core/api/routers/agent_history.py:1795` (checks: 2). _semantic_conversation_ids (and the probe at 1732) swallow a database error without a session rollback, then the caller runs the lexical fallback on the same session.
  Scenario: On PostgreSQL the vector query fails, for example on an embedding dimension mismatch. The transaction is aborted, so the lexical query raises InFailedSqlTransaction and the search returns 500 instead of falling back.
- `backend/core/api/routers/analytics.py:155` (checks: 2). _improvement_points guesses the metric scale from the size of the delta: any gain of at most 1 is multiplied by 100.
  Scenario: A run scored on a 0-100 metric goes from 80.0 to 80.5. The dashboard counts it as 50 points, ranks it above a real 10-point gain, and inflates average and best improvement.
- `backend/core/api/routers/share.py:244` (checks: 2). Shared runs show their result only when the status is success. The detail route also shows it for stopped runs.
  Scenario: An owner shares a run that stopped at its spending limit and has a best result. The owner sees the result, but a visitor on /share/&lt;token> gets blackbox_result null.
- `backend/core/billing/budgets.py:234` (checks: 2). limit_spent_cents sums operation actuals, but waive_interrupted_work lowers only budget.settled_units. Waived work therefore still shows as spend against the limit, unlike available_cents and the admission check.
  Scenario: A 1000-cent run spends 600, and a restart waives 200. available_cents is 600, but limit_spent_cents stays 600. The budget card and engine spend notice overstate spend, and budget_probe sees 400 unspent.
- `backend/core/billing/mcp_broker.py:603` (checks: 2). _list reads only the first tools/list page and then drops nextCursor, so tools on later pages are lost without an error.
  Scenario: A server returns 50 tools and a nextCursor. A tool on page 2 is missing from the roster, its call is refused as outside the roster, and a tool_filter naming it raises 'unavailable tool names'.
- `backend/core/billing/model_dispatch.py:797` (checks: 2). _attempt_quotes keeps the full priced request body of every call that has an operation key, and nothing in the class evicts an entry.
  Scenario: A long run makes thousands of guest calls, each with a unique model-attempt id and a large prompt. Every body stays in worker memory until the dispatcher is dropped, so memory grows with the whole run's traffic.
- `backend/core/billing/package_broker.py:169` (checks: 2). One malformed wheel filename in a registry index makes the whole index request fail. parse_wheel_filename raises a ValueError subclass outside any handler, while other unusable links are skipped with continue.
  Scenario: A project's index lists one old wheel with an invalid version or build tag. The index action raises, the mailbox answers 422, and the sandbox cannot install any version, including valid new wheels.
- `backend/core/connectors/huggingface.py:324` (checks: 2). current_token treats every refresh failure as an expired link, including a 502 when Hugging Face cannot be reached.
  Scenario: The access token is stale and huggingface.co times out once. The connector is marked invalid, and the user is told to reconnect although the refresh token is still good.
- `backend/core/local/chat_providers/muse.py:1389` (checks: 2). close() lacks acp's final group SIGKILL (acp.py:2463-2466). The same gap is in fx.py:1533, pi.py:2507, codex.py:2282, opencode.py:1690 and claude.py:2695.
  Scenario: The CLI crashes while a shell command runs in its group, so returncode is set and no signal is sent. Or the CLI exits on SIGTERM while its child ignores it. The child keeps running after close().
- `backend/core/notifications/notifier.py:101` (checks: 2). The terminal-event dedupe key is only event_type:run_id, so a run resumed in place never sends a second failed or finished notification.
  Scenario: A run fails and the user gets the alert. The user resumes it and it fails again. The key failed:&lt;id> already exists, notify hits IntegrityError and returns None, so the user is never told.
- `backend/core/service_gateway/dashboard.py:1020` (checks: 2). _search_semantic filters, sorts and shows je.created_at, but embedding_pipeline/core.py:352 sets that to the indexing time. The lexical and BM25 copies, and the facet code, use jobs.created_at.
  Scenario: A job is created on 1 December and first embedded on 3 December by a backfill. Semantic search with date_to 2 December omits it and otherwise shows 3 December. Lexical search returns it with 1 December.
- `backend/core/service_gateway/optimization/blackbox/runner.py:823` (checks: 2). image_content_part calls Path(image).is_file() on a base64 string before decoding it. On Python versions before 3.14, is_file raises OSError for an over-long name.
  Scenario: A metric calls llm(images=&lt;base64 of a normal PNG>), a documented shape. The string exceeds the path limit, so is_file raises 'File name too long' and the case fails. The test uses only tiny images.
- `backend/core/storage/dataset_library.py:423` (checks: 2). commit_staged commits the metadata row before it writes the blob in a second transaction, with no cleanup on failure.
  Scenario: The blob put fails after the metadata commit. The dataset is listed but its rows return 404. A re-save of the same rows matches find_by_hash and returns the broken entry, so a retry never repairs it.
- `backend/core/worker/hardening_runner.py:1665` (checks: 2). _tree_text reads at most 20,001 bytes and then decodes strictly as UTF-8. A cut inside a multi-byte character raises UnicodeDecodeError, and the whole file is skipped as if it were binary.
  Scenario: A Hebrew source or README file larger than 20,001 bytes whose byte 20,001 falls mid-character disappears from the attacker sessions' tree text, with no log or cut note.
- `desktop/src/main/agent-browser.ts:370` (checks: 2). parseChord uses the character code as the Windows virtual key code for punctuation, but those numbers belong to other keys.
  Scenario: The agent sends key ".". CDP gets windowsVirtualKeyCode 46, which is Delete (190 is correct), so pages see a Delete keydown. "'" gives 39 (ArrowRight), "-" gives 45 (Insert).
- `desktop/src/main/index.ts:355` (checks: 2). The sandbox sweep removes every container with a Skynet sandbox label, with no app or owner filter. Skynet and Skynet Staging share one container system.
  Scenario: Skynet runs a job. The user opens or quits Skynet Staging. removeSandboxes (lines 355 and 845) deletes the job VMs of the running production app, and its job fails.
- `desktop/src/main/sandbox-image.ts:66` (checks: 2). removeOlderTags deletes every skynet-local-sandbox tag except its own. That includes the bundled image of the side-by-side app and the skynet-local-sandbox:user-&lt;hash> images that the backend builds.
  Scenario: Skynet Staging starts while Skynet runs, with a different image tag. The production image is deleted, so the next production sandbox cannot find it. Each normal launch also deletes the user-built images.
- `frontend/src/app/chat/share/[token]/layout.tsx:7` (checks: 2). generateMetadata calls msg() without awaiting the parent. Same in datasets/layout.tsx:7, datasets/share/[token]/layout.tsx:8, share/[token]/layout.tsx:8 and optimizations/[id]/layout.tsx:10.
  Scenario: Sibling layouts state that Next starts every segment's generateMetadata at once. A Hebrew request after an English one can read the previous request's catalog, so the tab title shows in the wrong language.
- `frontend/src/features/agent-panel/components/DatasetUploadCard.tsx:145` (checks: 2). When staging fails, neither the wizard context nor the override clears an earlier upload's staged_dataset_id, though dataset_ready stays true.
  Scenario: The user uploads A, which stages, then uploads B, whose staging fails. The chat says B is attached, but shared state still holds A's staged id, so an agent submit can run on A instead of returning 422.
- `frontend/src/features/agent-panel/components/GeneralistPanel.tsx:875` (checks: 2). handlePickConversation has no stale-request guard after awaiting getConversation, so a late load takes over the chat on screen.
  Scenario: The user clicks unloaded chat A, then chat B or New chat before A's request returns. When A arrives, openConversation and setActiveId switch the panel to A, away from the last choice.
- `frontend/src/features/agent-panel/components/GeneralistPanel.tsx:1911` (checks: 2). After the async workspace save, sendWithPicks sends to whichever chat is active then, not to the chat that asked for the folder.
  Scenario: The user picks a folder in chat A and switches to chat B before setChatWorkspace resolves. The 'folder picked' message goes to chat B, and chat A never continues.
- `frontend/src/features/agent-panel/components/SecretRequestCard.tsx:78` (checks: 2). Save sends only the hosts known locally. If the saved-secrets list is still loading or failed (error swallowed at line 52), storedHosts is null and the PUT carries only the new host, or none.
  Scenario: Secret API_KEY is approved for a.com. GET /secrets fails; the agent asks for it on b.com and the user types the value. PUT sends allowed_hosts [b.com], so the a.com approval is lost and later runs cannot send it there.
- `frontend/src/features/artifacts/kit/use-dataset-rows.ts:546` (checks: 2). Dataset writes by the agent or a job do not refresh an open view, although the file doc promises it. Nothing in the frontend dispatches skynet:artifact-data-changed.
  Scenario: A user keeps the component view open and focused while a job writes labels. The rows stay stale until the window loses and regains focus, and the user's next save on a changed row gets a conflict.
- `frontend/src/features/artifacts/lib/bridge-client.ts:14` (checks: 2). model.call uses the general 30 s frame timeout, while the backend model client waits for lm_request_timeout_seconds. The backend still finishes and bills the call.
  Scenario: An artifact calls a slow reasoning model with max_tokens 4096 and the answer takes 45 s. The page gets a timeout error, the late answer is dropped, and the artifact's budget is still charged.
- `frontend/src/features/billing/components/ByokJsonImport.tsx:60` (checks: 2). JSON import accepts provider "custom", but ByokKeysSection renders rows only for BYOK_PROVIDERS, which has no "custom" entry.
  Scenario: A user imports the built-in example with a custom endpoint. The toast reports success, but no row shows the saved key, so the user cannot see, disable or remove it.
- `frontend/src/features/billing/components/UsageTab.tsx:190` (checks: 2). On the web, a failed usage read is silently replaced by figures derived from the wallet's recent ledger.
  Scenario: GET /billing/usage returns 500 on the web app. The tab shows zero tokens and cost from only the recent wallet rows, or an empty period, with no error or retry.
- `frontend/src/features/billing/providers/balance-provider.tsx:217` (checks: 2). beginSync takes its baseline from the wallet before the first wallet load, so the post-checkout sync ends too early on the web.
  Scenario: A user with 5 USD returns to /?billing=success. The mount effect runs with EMPTY_WALLET, so the baseline is 0. The first poll reads the old 500 cents, which differs, so polling stops before the webhook lands.
- `frontend/src/features/dashboard/hooks/use-jobs-list.ts:79` (checks: 2). fetchJobs applies its result with no staleness check, so a slow earlier response can overwrite a newer one.
  Scenario: Go to page 2, then quickly to page 3. If page 2 answers last, its rows show under page 3's offset. After a Local/Web switch, a late old-side answer also sets dataSide back, so swapping stays true until the next fetch.
- `frontend/src/features/datasets/components/DatasetCard.tsx:130` (checks: 2). The card's onKeyDown handles Enter and Space bubbling from nested action buttons and from the portaled share dialog; the actions wrapper stops only click events.
  Scenario: Focus Rename or Delete with Tab and press Enter: the default click is prevented and the dataset opens instead. Pressing Space in the share dialog's input also bubbles through React and opens the dataset.
- `frontend/src/features/docs/content/en/mcp.md:59` (checks: 2). Public MCP docs tell users that check_run and start_run check and start runs, but the server always refuses both with 410 optimization.dspy_run_retired.
  Scenario: A user follows the documented flow. The agent calls start_run with max_cost_cents and always gets a refusal. In the sections seen, the docs name start_run, not repo_draft_start. The de page and faq.md repeat it.
- `frontend/src/features/explore/components/SearchBar.tsx:88` (checks: 2). The effect copies the committed URL text into the draft whenever `text` changes, even if the user typed more since that commit.
  Scenario: User types "abc" and pauses 250 ms, so "abc" commits. They type "d" before router.replace updates the search params. When text becomes "abc", the draft resets and "d" is lost.
- `frontend/src/features/optimizations/components/OverviewTab.tsx:79` (checks: 2). RepoCandidateBrowser gets no source and has no source prop, so RepoVersionBrowser reads the repository tree and files from the local API even for a hosted run.
  Scenario: In the Mac app, open a hosted repository run and select a trajectory candidate. The drawer requests the local /repository/tree and /repository/file for an unknown run, so files show the fetch-failed notice. The Best version tab passes source.
- `frontend/src/features/settings/components/PrivacyTab.tsx:283` (checks: 2). The analytics switch has no accessible name; SettingsRow does not link its label to the control.
  Scenario: A screen reader user reaches the telemetry opt-out and hears only "switch, on", with no hint of what it controls. PrefSwitch already links the label.
- `frontend/src/features/settings/components/SettingsModal.tsx:1112` (checks: 2). After a failed token read, ApiTab treats the unknown state as "no token" and offers Generate.
  Scenario: The user has a live API token and GET fails once. The tab shows an error and a Generate button. A click makes the backend delete the previous token, so running integrations stop working without a warning.
- `frontend/src/features/storage/components/StorageCategoryDrawer.tsx:108` (checks: 2). A single delete removes a row but does not adjust anchorIndex, so the next shift-select range starts from the wrong row.
  Scenario: Tick row 5, delete row 2 with its trash button, then shift-click a row above. The range ends at old index 5, now old row 6, so an unchosen item is selected and bulk delete removes it.
- `frontend/src/features/submit/components/SlideToStart.tsx:132` (checks: 2). fire() sets launched=true, and only a change of `starting` clears it. The knob stays locked when submit returns before it sets submitting.
  Scenario: In use-unified-wizard submit(), prepareLaunch returns "syncing", "changed" or "failed". Only a toast shows and submitting stays false. The knob stays at the end, locked, until the component remounts.
- `frontend/src/features/submit/components/SlideToStart.tsx:324` (checks: 2). onPointerCancel uses the same end() handler as onPointerUp, so a cancelled press with no movement counts as a click and launches the run.
  Scenario: On touch, the user presses the knob and the system cancels the pointer before a 3px move, for example for a system gesture. end() sees moved=false, calls flyAndLaunch, and a paid run starts.
- `frontend/src/features/submit/hooks/use-hardening.ts:81` (checks: 2). `hardeningTarget` always sends `provider: "github"` and ignores `repo.provider`. The run submit sends `repo.provider ?? "github"` (repo-run.ts:621).
  Scenario: A user picks a repository on another supported host, then starts metric hardening. The job asks for `owner/name` on GitHub, so it fails or hardens against a different GitHub repository with the same name.
- `frontend/src/features/submit/lib/clone-payload.ts:157` (checks: 2). `legacyRepo` drops the stored `target.repo.provider`, and a draft without a provider means GitHub.
  Scenario: A user clones a run of a repository on a non-GitHub host. The wizard loads the same `owner/name` as a GitHub repository, so the repo check refuses it or the run uses the wrong repository.
- `frontend/src/features/trajectory/components/AgentRunViewer.tsx:143` (checks: 2). One failed poll permanently ends live streaming and hides the loaded transcript: the catch sets failed and returns with no retry, and nothing resets failed.
  Scenario: A user watches a running agent. One 2-second poll hits a network drop or a 502. The tabs and transcript are replaced by the load error, and polling stops until the user reopens the viewer.
- `frontend/src/features/trajectory/components/TrajectoryTree.tsx:716` (checks: 2). The score ring scales by the highest score as if it were the best, and ignores minimize runs.
  Scenario: In a minimize run with scores 800, 300 and 120, the winner (120) shows a 15% ring and the worst (800) shows a full ring. The code comment says the scale is the best candidate.
- `frontend/src/features/trajectory/components/TrajectoryTree.tsx:858` (checks: 2). Tree nodes are focusable treeitems but have no key handler, and unselected nodes and ghosts have tabIndex -1.
  Scenario: A keyboard user tabs to the selected node and presses Enter or an arrow key. Nothing happens, so the drawer cannot open and other candidates cannot be reached. ClimbChart handles Enter and Space.
- `frontend/src/shared/hooks/use-jobs-stream.tsx:71` (checks: 2). After an `idle` event the stream closes without polling, and it reopens only when hasActive changes. If hasActive stays true, live updates stop. Found by reading, not run.
  Scenario: The last job ends and the server sends idle. A new job starts before the consumers refetch, so they still report active. hasActive never flips, and the list stops updating.
- `frontend/src/shared/lib/parse-dataset.ts:56` (checks: 2). A quote in the middle of an unquoted CSV field starts quoted mode, so commas and newlines are swallowed until the next quote.
  Scenario: Upload a CSV with a row such as `5" pipe,3`. The remaining rows merge into one field and disappear, with no error.
- `frontend/src/shared/lib/parse-dataset.ts:111` (checks: 2). Excel columns come only from the first data row's keys, and sheet_to_json omits empty cells.
  Scenario: Upload an .xlsx whose first data row has a blank 'answer' cell. The 'answer' column is missing from the parsed columns although later rows contain it.
- `frontend/src/shared/lib/schedule-rule.ts:448` (checks: 2). toggleSlot cannot turn off a slot that is in both the repeat and extra. It adds skip but keeps extra, and extra wins in checkTimesOn and in the worker.
  Scenario: Weekly Monday rule: click Tuesday the 20th (adds extra), then click the Tuesday weekday header. Click the 20th to turn it off: the check stays on and still runs.
- `frontend/src/shared/ui/agent/agent-bubble.tsx:84` (checks: 2). A failed call is hidden as 'superseded' when any later call of the same tool succeeds or runs, even when it is unrelated. The later call is also marked as a retry.
  Scenario: An agent runs Bash 'npm test', which fails, then Bash 'ls', which succeeds. The transcript drops the failed test step and shows 'ls' as a retry, so the user never sees the failure.
- `frontend/src/shared/ui/app-date-picker.tsx:214` (checks: 2). Arrow keys are hard-coded for RTL: ArrowLeft always moves to the next day and ArrowRight to the previous one.
  Scenario: With the English UI the grid renders LTR (dir=getActiveDir()). Pressing ArrowRight on the 15th moves focus left to the 14th.
- `frontend/src/shared/ui/excel-filter.tsx:434` (checks: 2). The Cancel button calls onApply(new Set()), which deletes the column's active filter.
  Scenario: A column is filtered to "failed". The user opens the dropdown and clicks Cancel to leave it unchanged; the filter is removed and all rows return.
- `infra/terraform/scripts/deploy.sh:111` (checks: 2). A failure inside register is lost: Bash clears errexit in command substitutions, so register echoes an empty ARN and returns 0. run_task then falls back to the family's latest revision.
  Scenario: register-task-definition is throttled, or trusted_revision dies. migrate_td is empty, run_task runs the latest (old image, unchecked roles) migrate revision, prints "migration ok", and new code later deploys without its migrations.

### Low

| Place | What |
| --- | --- |
| `.github/workflows/uptime.yml:78` | The stale-deploy age uses the oldest commit date in the range, not the time that the change reached main. |
| `backend/core/api/interview_model.py:71` | _measured_at starts at 0.0 and is compared with time.monotonic(), which counts from host boot on Linux. A never-measured state looks fresh for the first 30 minutes of host uptime. |
| `backend/core/api/model_catalog.py:1924` | MODEL_CATALOG_TTL_SECONDS=0 freezes the catalog instead of disabling the cache. |
| `backend/core/api/observability.py:682` | The conversation and staged-dataset sweepers release the leader lock before they purge. |
| `backend/core/api/routers/code_validation.py:194` | The sample-row warning is always emitted, because `ValidateCodeRequest.sample_row` defaults to `{}` and the check is `is not None`. |
| `backend/core/api/routers/models.py:257` | discover_models_at_endpoint promises never to raise, but it catches only URLError, TimeoutError and ValueError. urllib does not wrap errors raised while reading the response. |
| `backend/core/api/routers/optimizations/detail.py:222` | The ETag leaves out execution_budget, which is read live, and resumable, so a changed body can still return 304. |
| `backend/core/api/routers/optimizations/log_stream.py:59` | After a reconnect, the filter id > after_id drops late-committed rows that the lookback window rereads. |
| `backend/core/api/routers/skills.py:291` | Replacing a skill checks the storage quota against the full new size, not the growth over the old files. |
| `backend/core/billing/issuing_float.py:141` | Every StripeError on the balance transfer counts as a refusal with 0 cents moved, also a connection timeout after Stripe made the transfer. |
| `backend/core/billing/issuing_float.py:260` | The funding alert is mailed twice to one inbox. send_alert already mails ALERT_EMAIL, and the twin openrouter_float._notify skips that recipient, but this copy does not. |
| `backend/core/billing/service.py:1326` | _create_checkout does not catch stripe.StripeError, while the portal and transaction calls map it to a 502 billing.provider_unavailable error. |
| `backend/core/billing/service.py:2146` | The refund delta subtracts all earlier clawbacks, including disputes, from Stripe's cumulative refunded amount, which counts refunds only. A refund after a partial dispute is under-collected. |
| `backend/core/connectors/github.py:711` | The repository tree cache and its locks never evict entries. The TTL only stops reuse of an entry; it does not free it. |
| `backend/core/connectors/langfuse.py:191` | The page size shrinks on the last request while the page number keeps counting in 100-row pages, so the last page starts at the wrong offset. |
| `backend/core/connectors/langfuse.py:201` | The default dataset name is URL-quoted, although it is a display name and not part of a URL. |
| `backend/core/local/byok_sync.py:534` | Lost wake-up: the loop checks `_again` and releases the lock, then `finally` takes the lock again to clear `_running`. |
| `backend/core/local/chat_providers/acp.py:1833` | `_finished`, `_tool_text` and `_plan_tools` use only the call id as key, though tool ids are unique only within one session (the file's own comment says so). |
| `backend/core/local/chat_providers/acp_registry.py:797` | The install lock counts as stale after 5 minutes, but an install step may run 20 minutes, and nothing refreshes the lock's mtime. |
| `backend/core/local/cli_login_folders.py:1635` | `run_copy` reads the Claude token before it waits for the vendor lock, although its comment says a run start waits for a running sign-in. |
| `backend/core/local/host_login.py:292` | _start_acp maps a failed or timed-out ACP authenticate call to start_failed, so the sign_in_failed code is never produced. |
| `backend/core/local/host_login.py:355` | A built-in CLI install shows status done from the shell exit before the binary check runs. The UI keeps the first non-running state, so a later install_failed never shows. |
| `backend/core/local/shell_integration.py:220` | MarkReader.scan keeps a partial mark only when the tail holds both ESC and `]`. A read that ends exactly after ESC drops it, so the mark is lost. |
| `backend/core/sandbox/egress_record.py:88` | parse_calls sorts by started_at outside the try, so a mix of timezone-aware and naive timestamps raises TypeError. A duration_ms of Infinity also raises an uncaught OverflowError in int(). |
| `backend/core/sandbox/providers/apple_container.py:1011` | exec joins cwd and the command as `cd -- DIR && COMMAND` without grouping, so the && covers only the first part of the command. |
| `backend/core/sandbox/providers/e2b.py:466` | Same drifted reserve loop: shield(reserving) in the cancel handler lets the reserve error replace the cancel. |
| `backend/core/sandbox/providers/kernel.py:415` | Same drifted reserve loop: shield(reserving) in the cancel handler lets the reserve error replace the cancel. |
| `backend/core/sandbox/providers/mosaic.py:495` | The cancel path awaits asyncio.shield(reserving), which re-raises the reserve's own error and replaces the CancelledError. Runloop, LangSmith and Daytona use asyncio.wait to prevent this. |
| `backend/core/sandbox/providers/openshift.py:671` | The cwd prefix 'cd -- X && command' guards only the first part of a compound command. |
| `backend/core/sandbox/providers/prime.py:489` | Same drifted reserve loop: shield(reserving) in the cancel handler lets the reserve error replace the cancel. |
| `backend/core/sandbox/providers/singularity_server.py:130` | The cwd is applied as an unquoted prefix `cd -- X && {script}`, so it binds only to the first list item of the command. |
| `backend/core/sandbox/providers/superserve.py:761` | stop() absorbs repeated cancels, so the sync bridge's 30 s stop bound does not hold and the shared event loop spins. Found by reading, not by running. |
| `backend/core/sandbox/providers/vercel.py:1312` | Same drifted reserve loop: shield(reserving) in the cancel handler lets the reserve error replace the cancel. |
| `backend/core/service_gateway/agents/apply_patch.py:270` | Two add-only chunks in one update are appended in reversed order, because sorted(reverse=True) keeps equal starts in original order and each insert goes to the same index. |
| `backend/core/service_gateway/agents/apply_patch.py:574` | An Add File operation with no '+' lines writes one newline instead of an empty file. |
| `backend/core/service_gateway/agents/cli_turn.py:3306` | _leaves_session treats any first word with a second slash as a path. _typed_command uses is_path, because a CLI can name a command by subfolder, such as /git/commit. |
| `backend/core/service_gateway/agents/docs_retrieval.py:321` | A failed refresh of the remote docs breaks search, although a good index is still in memory. |
| `backend/core/service_gateway/agents/generalist.py:3989` | The go_back_to_screen tool description is garbled: "...belongs there; that you pick up the request there in the wizard's next turn." |
| `backend/core/service_gateway/agents/repo_browser.py:206` | list_repo_folder uses the same 12-files-per-folder cap as the prompt tree, so file names after the twelfth can never be listed with the read tools. |
| `backend/core/service_gateway/agents/repo_browser.py:214` | _render adds the 'tree cut here' note when the line count equals the budget, even if nothing was left out. |
| `backend/core/service_gateway/agents/repo_browser.py:328` | The base _cut_note always names GitHub, but RepoBrowser also serves other hosts through repo_hosts. |
| `backend/core/service_gateway/dashboard.py:1541` | _search_bm25 returns search_type "bm25", but the router response model (api/routers/dashboard.py:157) allows only "semantic" or "lexical". |
| `backend/core/service_gateway/optimization/blackbox/harnesses/deerflow.py:321` | DeerFlow sets max_retries 2 on its model client, while codex.py and fabric.py force 0 because the gateway must see no hidden retries (SKY-1170). |
| `backend/core/service_gateway/optimization/blackbox/tests/test_harness_bridge.py:502` | The finally block restores HOME from Path.home(), which reads the HOME value that the test just replaced. |
| `backend/core/service_gateway/optimization/blackbox/tests/test_runner.py:2518` | In _command_metric_run, `for key in drop` overwrites the `key` parameter (the model key). |
| `backend/core/service_gateway/tests/test_os_sandbox.py:558` | test_the_read_of_a_git_config_starts_no_program needs the sandbox to start but has no on_mac mark, unlike the other tests that use the fake runtime this way. |
| `backend/core/storage/dataset_library.py:515` | update_rows commits metadata, then writes the blob without the dataset lock that write_columns uses. |
| `backend/core/storage/usage.py:460` | compute_user_storage_items sizes and ranks optimizations by jobs.stored_bytes only, and chats without embeddings. Its docstring and StorageItem promise the full footprint, as the category drawer reports. |
| `backend/core/worker/continuous_schedule.py:60` | The slot validator uses strptime, which accepts unpadded dates, but later code needs zero-padded ISO text. next_runs calls date.fromisoformat on the raw slot. |
| `backend/load_tests/run_all.py:349` | _bring_up runs before the try block, so a failed compose up skips the teardown in finally. |
| `backend/load_tests/scenarios/failure_injection.py:98` | _kill_replica ignores the docker kill exit code and always returns True after it finds a container id. |
| `backend/load_tests/scenarios/failure_injection.py:309` | The scenario never sets slo_passed, although its docstring says it asserts recovery and idempotency. run_all counts only slo_passed False as a failure. |
| `backend/load_tests/scenarios/mixed_realistic.py:186` | Load scenarios submit to POST /run, which no longer exists; the only submit route is /blackbox/run. The same call is in submission_burst.py:68, full_lifecycle.py:71, dashboard_read.py:74 and failure_injection.py:154. |
| `backend/tests/locustfile.py:100` | The load test submits to /run, a route that the API no longer registers. |
| `benchmarks/agent_bench/bench/checks.py:143` | answer_is_hebrew says Hebrew letters must outnumber Latin letters, but the code passes when Hebrew is only half the Latin count. |
| `benchmarks/agent_bench/bench/fixtures.py:1047` | make_job derives model_settings from the default model name before it applies overrides, so the settings name the wrong model. |
| `benchmarks/agent_bench/bench/handlers/jobs.py:345` | clone_job, and _reset_to_pending for retry and restart, do not clear best_pair_label, completed_pairs, failed_pairs, summary_text and execution_budget. job_summary returns all of them. |
| `desktop/scripts/release-mac.mjs:110` | currentManifest treats every AWS error as 'no release exists', so the version guard is skipped silently. |
| `desktop/src/main/agent-browser.ts:365` | parseChord cannot express the plus key, because it splits on "+" and then takes an empty last part. |
| `frontend/src/app/boardui.css:215` | The reduced-motion block disables .bui-tooltip and .bui-menu but omits .bui-menu-classic, which dropdown-menu.tsx uses. |
| `frontend/src/app/chat/cli-controls.client.test.tsx:16` | pageErrors collects jsdom and uncaught React errors, but no test in this file ever asserts on it, although the comment says the test fails on them. |
| `frontend/src/app/layout.tsx:70` | ogLocale only replaces the hyphen, so it does not give the language_TERRITORY form that its comment requires. |
| `frontend/src/app/robots.ts:11` | robots.txt disallows /login, but the login layout sets index: true, a canonical URL and a meta description for search. |
| `frontend/src/features/agent-panel/components/FolderRequestCard.tsx:72` | The card marks the folder as chosen before the panel saves the binding, and nothing reverts it when the save fails. |
| `frontend/src/features/agent-panel/components/tool-renderers.tsx:349` | The toggle_pin summary reads args.pinned or args.value, but the toggle route takes only optimization_id. `pin` is therefore always false. |
| `frontend/src/features/agent-panel/lib/tool-results.ts:88` | excerpt() deletes every `_`, `*`, `~` and `\|` character, not only markdown emphasis marks. |
| `frontend/src/features/artifacts/components/JobsTab.tsx:417` | When a hidden Activity shows again, the effect resets next and output, but a read already in flight still applies its later offset, so earlier output is lost with no dropped notice. |
| `frontend/src/features/artifacts/components/PaneHost.tsx:966` | The close button runs close(tab) about 160 ms later from the click-time closure, so row, current and opened are stale when two tabs close quickly. |
| `frontend/src/features/artifacts/hooks/use-artifact-jobs.ts:301` | Each poll tick invalidates the read still in flight, so slow reads never apply. |
| `frontend/src/features/auth/components/LoginView.tsx:394` | A temporary diagnostic handler shows raw browser exception text to users when passkey enrollment fails. |
| `frontend/src/features/billing/providers/balance-provider.tsx:155` | The window focus handler calls readHosted(true), which skips the 30-second limit that hostedBalanceReader documents for focus reads. |
| `frontend/src/features/connectors/components/ConnectorImportDialog.tsx:303` | The retry counter never resets, so one retry turns off the fresh-listing cache check until the component unmounts. |
| `frontend/src/features/dashboard/components/AdminDashboard.tsx:402` | loadDashboard has no stale-response guard, so an older range's answer can overwrite the newer one. |
| `frontend/src/features/datasets/components/DatasetsSkeleton.tsx:18` | The skeleton's action slots describe tag, edit, share, rename and delete, but DatasetCard now renders only share, rename and delete. |
| `frontend/src/features/experience/components/IntakeHost.tsx:372` | Skipping a rerun setup overwrites the saved intake answers with empty ones. |
| `frontend/src/features/local-runtime/components/HostLoginTerminal.tsx:217` | The unmount cleanup cancels only when the view is already "running". A start request still in flight is not cancelled, and start() does not check for unmount. |
| `frontend/src/features/local-runtime/hooks/use-local-skills.ts:49` | Loaded skills are keyed only by account, not by folder, so another folder's project skills stay in the "@" menu. |
| `frontend/src/features/optimizations/components/LogsTab.tsx:491` | Only the first 300 filtered rows render, also when the sort is oldest first, so the newest logs never show and follow mode cannot reach them. |
| `frontend/src/features/settings/components/NotificationsTab.tsx:489` | Unmount cleanup clears the pending hold-minutes timer and does not save the value. |
| `frontend/src/features/settings/components/PrivacyTab.tsx:210` | The setup answer sets modelPolicy before the save, and a failed save never restores it. |
| `frontend/src/features/settings/components/SettingsModal.tsx:329` | UsernameCombobox cancels only the debounce timer, not a request in flight, so an older answer can replace a newer one. |
| `frontend/src/features/settings/components/SettingsModal.tsx:663` | The storage table polls every 5 seconds through loadOverrides, which shows an error toast on every failure. |
| `frontend/src/features/settings/components/SetupBillingSetting.tsx:63` | An unknown value renders as on, and a failed read is swallowed at line 31, against the comment that no guessed value shows. |
| `frontend/src/features/sidebar/components/Sidebar.tsx:1147` | The rename field is prefilled with the fallback display name, but the no-change check compares with job.name ?? "". |
| `frontend/src/features/submit/agentic-ide/review/editor.tsx:97` | The inline diff compares the raw base text with CodeMirror's document text, which always uses LF. A CRLF base therefore never matches line by line. |
| `frontend/src/features/submit/components/ModelPicker.tsx:388` | Dismissing the popover calls only setOpen, so the search text is not cleared. close() clears it, but only after a pick. |
| `frontend/src/features/submit/components/v2/RepoTargetCard.tsx:608` | connect() returns silently while the connectors still load, and nothing starts the sign-in once they finish loading. |
| `frontend/src/features/submit/components/v2/RepoTargetCard.tsx:662` | create() patches the draft from the `repo` captured at click time, after an awaited network call. The folder dialogs use latestRepo.current for exactly this case. |
| `frontend/src/features/trajectory/components/TrajectoryDrawer.tsx:941` | usePromptView reads localStorage in an effect without a try block, although its write and useDrawerWidth both guard storage errors. |
| `frontend/src/features/trajectory/components/TrajectoryDrawer.tsx:1005` | The drawer's own diffLines allocates a full (m+1)*(n+1) Int32Array with no size cap, unlike the shared diff-rows version, which caps at 4M cells. |
| `frontend/src/features/trajectory/components/TrajectoryDrawer.tsx:1071` | diffWords allocates a full LCS table over every token of both whole texts with no size cap, and runs twice per entry. |
| `frontend/src/shared/hooks/use-stream-with-poll-fallback.ts:111` | A 401 on the stream starts no polling by default, and the run detail page passes neither onAuthError nor pollOnlyOnClosed, so the failure is silent. |
| `frontend/src/shared/lib/api.ts:2665` | importConnectorRef does not use changesStorage, but importHuggingFaceDataset, saveDataset and cloneDataset do. ConnectorImportDialog does not fire the event either. |
| `frontend/src/shared/lib/api.ts:3728` | deleteJob and bulkDeleteJobs fire no storage-changed event. OptimizationDetailView fires it by hand, but the sidebar and dashboard delete paths do not. |
| `frontend/src/shared/lib/formatters.ts:127` | formatBytes does not move to the next unit when rounding reaches 1024. formatStorageSize has this fix, but formatBytes does not. |
| `frontend/src/shared/lib/linkify.tsx:19` | Trailing punctuation stripping always removes a closing parenthesis, even when it is balanced inside the URL. |
| `frontend/src/shared/ui/agent/composer-model-menu.tsx:584` | Enter in the empty search field ignores freeConnect and chooses the first free model, while a click on the same row starts the OpenRouter connection. |
| `frontend/src/shared/ui/agent/file-preview-body.tsx:66` | The plain-text fallback for code and Markdown previews never shows, because the `ssr: false` dynamic component has its own Suspense boundary with an empty fallback. |
| `frontend/src/shared/ui/agent/markdown-mermaid.tsx:189` | The zoom handler calls preventDefault in React's onWheel, which is a passive listener, so the call has no effect. ZoomImage in media-attachments.tsx uses a native listener for this reason. |
| `frontend/src/shared/ui/agent/markdown-visualization.tsx:172` | The effect attaches dom-ready to frame.current, which is null while the error state shows. The effect does not run again after the webview mounts. |
| `frontend/src/shared/ui/agent/media-attachments.tsx:1009` | endHold always sets skipClick, but a hold that ends by pointerleave or pointercancel produces no click on the video, so the flag stays set. |
| `frontend/src/shared/ui/agent/message-markdown.tsx:157` | useHighlight sets mounted.current to false in an effect cleanup and never sets it back to true. |
| `frontend/src/shared/ui/agent/message-time.ts:248` | separatorParts uses `days &lt;= 7` for the weekday name, but its docs and tooltipText (`days &lt; 7`) say only within a week. |
| `frontend/src/shared/ui/app-date-picker.tsx:228` | PageUp/PageDown use setMonth without clamping the day, so long months overflow. |
| `frontend/src/shared/ui/code-editor.tsx:510` | The Format button is shown and enabled in readOnly mode, though its result cannot be applied. |
| `frontend/src/shared/ui/excel-filter.tsx:451` | Applying with nothing selected passes an empty set, which means "no filter". |
| `frontend/src/shared/ui/provider-logo.tsx:84` | loadLogo caches a failed fetch (null) in logoRequests for the life of the page, so a logo request is never retried. |
| `frontend/src/shared/ui/schedule/schedule-calendar.tsx:185` | The calendar passes today as the interval anchor to checkTimesOn, but the worker's next_runs accepts the schedule's own start as anchor. |
| `frontend/src/shared/ui/sortable-table.tsx:35` | sortRows says nulls always sort last, but it multiplies the null comparison by the direction sign, so descending order puts nulls first. |
| `frontend/src/shared/ui/xterm-view.tsx:445` | The effect that sets disableStdin runs before the async import creates the terminal, and the constructor does not set disableStdin or respect running. |
| `infra/terraform/scripts/secrets.sh:80` | keys_for runs in a process substitution, so its failure is ignored and gives an empty required-key list. check then reports success; put (line 71) skips its missing-key check. |
| `scripts/agent/maintain.sh:108` | npm outdated failures become an empty dict and are recorded as OK. |
| `scripts/agent/maintain.sh:122` | A failed uv outdated check is recorded as OK, because stderr is discarded and a failed pipeline takes the else branch. |
| `scripts/agent/maintain.sh:147` | The merged-worktree check treats a new branch with no commits as merged, because its head is an ancestor of origin/staging. |
| `usercontent/host.mjs:314` | markupIn forwards only the first argument, so setHTML, setHTMLUnsafe and parseHTMLUnsafe lose their options argument. |

## 7. Not read or not checked

Files that the audit did not read:

- `frontend/src/shared/lib/generated/`: generated i18n catalogs.
- `backend/core/api/static/scalar/`: a vendored, minified bundle and its style files.
- `.dagger/modules/skynet-ci/clients/` and `.dagger/modules/skynet-ci/sdk/`: generated or vendored SDK code.
- Markdown, JSON, TOML, lock, font, image and text files. The defenders opened some of them to check a use.

Limits:

- Agents ran no tests, builds, linters or servers.
- One reader read each file. A second full read can find more.
- Applied migrations in `backend/alembic/versions/` were read, but the audit does not propose to remove them.
- The parts of lines after 1,800 characters were cut.
- The audit cannot see API users outside this repository. Check request logs before you remove a public route.
- The third agent did not check small, low-risk copies, repeated tests and comments.
- Bug scenarios come from reading. Nobody reproduced them.

## 8. All findings

Findings of 10 lines or more have a description. Smaller findings have only a place and a count.
Codes: DC dead code, DL same logic again, RT repeated test, TF test that cannot fail, NL old support, OA abstraction, NW wrapper, IC impossible case, CR comment, OT other. Risk: L low, M medium, H high.

### `.agents/skills/skynet-test-accounts` (14 lines)

- `test_account.py:47-60` TF 14 L. Two tests assert that literal phrases occur in the argparse help text and in SKILL.md.

### `.dagger/modules/skynet-ci` (40 lines)

- `src/skynet_ci/__init__.py:833-863` DC 31 L. source_exclude_proof is a Dagger function with no @check mark.
- Small: `tests/test_causes.py` 584-592 RT 9

### `.github/workflows` (14 lines)

- `ci.yml:375-396` DL 14 L. Five copied if-blocks check each needed job result; the backend gate has four more copies. Copy: `ci.yml:123`.

### `backend` (3 lines)

- Small: `docker-compose.yml` 48-50 OT 3

### `backend/core` (159 lines)

- `conftest.py:51-68` IC 17 L. _load_test_durations checks names, bools, overflow, infinity and negatives entry by entry, then prints a pluralized warning.
- `i18n.py:38-58` DC 21 L. 21 TERM_* entries in _TERM_KEYS, resolved lazily through module __getattr__.
- `i18n.py:82-115` IC 12 L. isinstance and .get fallbacks for missing or wrongly typed terms, messages and backend.sampleDatasets sections.
- `i18n_en.py:356-365` DC 10 L. wizard.optimizer_unknown and wizard.module_unknown templates that describe DSPy optimizers and modules.
- `i18n_keys.py:536-599` DC 64 L. Generated `TermKey` enum has no Python consumer. Remove its emitter in scripts/generate_i18n.py (around line 381), then regenerate.
- Small: `config.py` 64-65 OT 1, 888-890 DC 3, 1138-1139 DC 2, 1664-1667 IC 4, 1842-1845 DC 4; `i18n.py` 172-179 DL 7; `i18n_en.py` 64-78 DC 7, 310-313 DC 3, 336-339 DC 4

### `backend/core/api` (324 lines)

- `agent_engine.py:22-36` NW 15 L. engine_agent_model returns model unchanged; job_store and username are documented as unused.
- `agent_engine.py:39-75` OA 13 L. _refuse_unusable_subscription is a separate helper with one call, from check_subscription_clis.
- `auth.py:183-195` DL 13 L. _as_utc copies desktop_auth.as_utc. Copy: `desktop_auth.py:170`.
- `dataset_access.py:97-121` DC 25 L. dataset_access.list_grants_for_user has no caller.
- `email_verification.py:32-45` DL 14 L. _aware is another copy of the naive-to-UTC helper. Copy: `desktop_auth.py:170`.
- `model_catalog.py:786-809` DL 11 L. _meta_max_input_tokens and _meta_max_output_tokens are identical except for the dictionary key. Copy: `model_catalog.py:799`.
- `model_fast_mode.py:103-115` NW 13 L. _fetch_fast_providers only forwards to _fetch_tier_providers with a constant tier set and has one caller.
- `observability.py:65-89` IC 20 L. Import fallbacks for python-json-logger, prometheus-fastapi-instrumentator and prometheus-client, including an old module path.
- `observability.py:668-685` DL 10 L. The sweep writes a non-PostgreSQL branch and a pg_try_advisory_xact_lock branch, each with the same purge call and exception handling. Copy: `observability.py:345`.
- `observability.py:710-786` DL 42 M. StagedDatasetSweeper copies StaleConversationSweeper: same init, start, stop, lock branch, error handling and _run loop. Copy: `observability.py:618`.
- `openrouter_byok.py:37-50` NW 14 L. own_openrouter_key only returns _verified_secret(engine, username, model); the private helper has no other caller.
- `preflight_execution.py:439-452` NW 14 L. run_preflight makes one gate call, then forwards to _run_preflight, which has no other caller.
- `remote_mcp_repo.py:1454-1469` DL 15 L. The nested guarded() is a verbatim copy of guarded() in build_remote_mcp, docstring included. Copy: `remote_mcp.py:347`.
- `repo_judge.py:239-248` DL 10 L. _as_utc reimplements the naive-SQLite-time-to-UTC conversion; _live_calls line 1218 writes it inline once more. Copy: `backend/core/storage/preflights.py:101`.
- `repo_judge.py:256-265` NW 10 L. _sha256 wraps one hashlib expression and has one caller, judge_call.
- Small: `app.py` 3-15 CR 4, 486-490 DC 5, 1021-1024 IC 2, 1580-1590 IC 7, 1721-1726 IC 4; `artifact_library_access.py` 153-162 DL 5 M; `chat_access.py` 168-177 DL 4 M; `dataset_access.py` 228-239 DL 6 M; `interview_model.py` 335-340 DL 3; `model_billing.py` 126-139 DC 6; `model_catalog.py` 605-605 NW 1, 1594-1599 IC 5; `observability.py` 211-213 IC 3, 269-271 IC 3, 296-317 IC 8; `remote_mcp_repo.py` 340-353 DL 6, 1920-1926 DL 5; `repo_judge.py` 867-879 DL 3; `suggest_model.py` 158-180 DC 4, 210-210 DC 1

### `backend/core/api/routers` (828 lines)

- `_helpers.py:312-321` NW 10 L. strip_api_key only forwards to scrub_model_config.
- `agent_history.py:1689-1698` DL 10 L. _vector_literal formats a float list as a pgvector literal; dashboard.py defines a function with the same name and signature. Copy: `backend/core/service_gateway/dashboard.py:705`.
- `analytics.py:674-728` DL 30 L. get_model_stats repeats the grouping, improvement, averaging and rounding loop of get_optimizer_stats with a different key. Copy: `analytics.py:581`.
- `analytics.py:1003-1013` NW 11 L. Nested _model_key only returns s.model_name or None.
- `artifact_bridge.py:374-389` DL 15 L. _not_found and _unstorable are third copies of the same artifact error builders. Copy: `artifacts.py:149`.
- `artifact_bridge.py:680-691` NW 12 L. Nested _route only forwards to model_route with job_store.engine and user.username.
- `artifact_library.py:303-318` DL 14 L. _not_found and _unstorable error builders are defined again here. Copy: `artifacts.py:149`.
- `billing.py:197-214` OA 16 L. `_custom_endpoint_reasoning` is a second pass that overwrites the `reasoning_efforts=[]` that `_custom_endpoint_models` just set.
- `billing.py:311-330` OA 12 M. Custom rows are added to `models`, then filtered out by `own_rows` and added again with a keyed value.
- `chat_media.py:549-569` DL 16 L. `copy_chat_media` repeats the whole insert-from-select row copy of `attach_media_to_chat`. Copy: `chat_media.py:492`.
- `dataset_library.py:238-287` NL 35 L. _mapping_columns tolerates legacy list mappings, and _schema_from_run_payload maps run columns to roles.
- `dataset_library.py:401-419` NW 11 L. _save_gated only forwards every argument to save_rows_gated and binds job_store and store.
- `dataset_library.py:786-837` DC 52 L. Route POST /datasets/library/from-optimization/{id} has no product caller. Its request model (lines 160-167) falls with it.
- `dataset_share.py:182-230` DL 30 M. _ensure_link and _sync_link_memberships copy the optimization sharing helpers; only the model class and id column differ. Copy: `share.py:376`.
- `docs_agent.py:201-216` DL 15 L. _client_address parses the last X-Forwarded-For hop with the same code and the same docstring reasoning as desktop_link.py. Copy: `desktop_link.py:250`.
- `docs_agent.py:384-394` DL 10 L. _field reads a key from a dict or an object, the same as _field in language_models.py. Copy: `backend/core/service_gateway/language_models.py:728`.
- `experience.py:20-38` NL 18 L. normalize_experience_level, _LEGACY_EXPERIENCE_LEVELS and EXPERIENCE_LEVELS map old new/familiar values. The only production caller is _response, on read.
- `experience.py:41-53` NL 13 M. new_account_intake_completed_at stamps the intake as done only in PR preview environments. Three call sites in accounts.py pass its result.
- `hardening.py:78-90` NW 13 L. _require_model only calls require_known_model(model, role=role) with the same arguments.
- `local_cli_usage.py:130-387` DC 13 L. Thirteen `del user` statements, one at the start of nearly every route body.
- `mcp_probe.py:1-142` DC 142 L. The whole POST /mcp/probe router has no caller: only app.py registers it (import and include_router, lines 170 and 1625). No frontend code or test uses it.
- `optimizations/lifecycle.py:253-266` NL 14 M. _refuse_resubmission exists only to end the always-failing clone and retry routes. It repeats the same error and detail text as _require_new_budget_configuration.
- `optimizations/lifecycle.py:522-554` NL 33 M. POST /optimizations/{id}/clone always ends in 409, yet declares a 201 status and CloneJobResponse and promises to 'queue N copies'.
- `optimizations/lifecycle.py:555-596` NL 42 M. POST /optimizations/{id}/retry can never succeed: every path raises 409, ending in _refuse_resubmission().
- `optimizations/listing.py:313-339` NL 15 L. A hasattr check plus an eight-query per-status fallback for stores without count_jobs_by_status_visible_to.
- Small: `_helpers.py` 399-404 NL 5 M, 561-564 NL 3 M, 866-869 NL 3 M, 922-925 NL 3 M, 938-942 NL 4 M; `accounts.py` 494-501 DL 6, 548-555 DL 6; `admin.py` 270-272 IC 3; `agent_history.py` 650-656 DL 5, 1026-1032 DL 6, 1636-1638 DL 3; `analytics.py` 111-114 IC 4, 202-206 IC 5, 419-434 NL 3, 946-956 DC 2; `artifact_library.py` 400-407 DL 5; `artifacts.py` 140-146 OT 6, 278-283 DL 6; `billing.py` 269-328 DC 5, 885-895 DL 9; `chat_changes.py` 25-25 DC 1; `connectors.py` 761-792 DL 8 M; `continuous.py` 184-209 DC 6; `dataset_share.py` 510-513 DL 3; `execution_budgets.py` 32-34 NL 2; `execution_runtimes.py` 31-79 DC 4; `generalist_agent.py` 3479-3485 DL 6, 5482-5496 DL 9; `mcp_connections.py` 406-409 DL 3; `notifications.py` 585-588 DL 3; `optimizations/_local.py` 18-18 DC 1, 73-76 CR 2, 176-201 OA 4, 204-210 DL 6; `optimizations/deletion.py` 285-291 DL 6; `optimizations/detail.py` 62-62 DL 1; `optimizations/lifecycle.py` 89-92 NL 3 M, 691-699 NL 2; `optimizations/listing.py` 48-48 DC 1, 341-363 NL 7; `optimizations/schemas.py` 51-55 DC 5 M; `optimizations/streaming.py` 26-26 DC 1; `optimizations/sync.py` 70-93 DL 5 M; `share.py` 235-262 DL 6 M, 883-895 DL 7; `submissions.py` 276-277 IC 2, 343-345 IC 3 M, 457-473 DC 1, 980-990 IC 9 M; `telemetry.py` 338-341 IC 3; `wizard.py` 255-256 IC 2, 440-447 IC 5; `wizard_preflight.py` 190-209 DL 7 M

### `backend/core/api/tests` (3,095 lines)

- `test_account_data.py:1162-1174` RT 13 L. test_a_refused_registry_delete_keeps_the_account repeats the refused-delete case through delete_account directly. Copy: `test_account_data.py:1119`.
- `test_account_data.py:1601-1625` RT 25 L. test_delete_provisioned_oauth_account_needs_no_password deletes a provisioned OAuth account. Copy: `test_account_data.py:940`.
- `test_account_data.py:2377-2393` DL 14 L. Creates a SQLite step-log shard with three tables and seeds one old pack plus one tree object. Copy: `test_account_data.py:2273`.
- `test_account_data.py:2464-2475` DL 11 L. Inline seeding of an old StoragePackModel and its TreeObjectModel. Copy: `test_account_data.py:2497`.
- `test_accounts.py:107-124` DL 15 L. Test-local DomainError handler that mirrors the app's code and params envelope. Copy: `test_account_data.py:217`.
- `test_admin_storage_router.py:77-103` DL 27 L. _base64url and _token (hand-rolled HS256 JWT signer) are byte-for-byte copies. Copy: `test_admin_router.py:112`.
- `test_agent_chat_compaction.py:824-905` RT 20 L. Four anchor-by-text tests repeat the same build, _store_by_text and _compacted_rows steps with different row tables.
- `test_agent_chat_compaction.py:2032-2063` RT 10 L. Two message-suggestion tests repeat the same three monkeypatches, call and .env assertion for a whole and a cut quote.
- `test_agent_engine.py:89-118` TF 30 L. Three tests check that engine_agent_model returns its argument, across hosted mode, local mode and five model values.
- `test_agent_engine.py:276-287` RT 12 L. Test that a stored task_subscription_cli triggers no login check.
- `test_agent_history_router.py:914-938` RT 13 L. Test that a fork dropping a steer copies no CLI session repeats the setup and both assertions of the preceding parametrized test. Copy: `test_agent_history_router.py:889`.
- `test_agent_ide_completion.py:375-392` RT 18 L. Test that the key lookup ignores a stored allowed_models list. Copy: `backend/core/billing/tests/test_byok_vault.py:1080`.
- `test_agent_settings_router.py:127-137` RT 11 L. Test, run in both modes, that the removed agent_engine setting and agent tab are unknown.
- `test_agent_tabs_router.py:305-318` RT 13 L. test_start_refuses_a_chat_deleted_before_the_write repeats the body of the parametrized write-refusal test with another error code. Copy: `test_agent_tabs_router.py:336`.
- `test_app_exception_handlers.py:24-164` TF 120 M. The test copies the status map, _problem_response, _format_field and all four exception handlers, then every test in the file checks that copy.
- `test_app_exception_handlers.py:279-316` RT 20 L. Separate tests repeat the same 422 and 500 requests: issue keys present, missing body field, no traceback. They add only key-presence checks.
- `test_app_integration.py:329-344` RT 16 L. test_health_no_worker_returns_503 passes a MagicMock whose threads_alive is False, not a missing worker.
- `test_app_integration.py:415-424` RT 10 L. test_cache_headers_health_differs_from_models asserts that two cache headers are not equal.
- `test_app_integration.py:458-471` RT 14 L. Two tests check that /openapi.public.json returns 200 and is a dict with 'paths'.
- `test_artifact_bridge_router.py:64-84` DL 19 L. _foreign_keys_on and the in-memory _MemStore are copied into this file. Copy: `test_artifact_jobs_router.py:42`.
- `test_artifact_bridge_router.py:108-119` DL 11 L. Same two mirrored error handlers written again in the bridge harness. Copy: `test_artifact_jobs_router.py:77`.
- `test_artifact_bridge_router.py:766-805` RT 17 L. Two tests for a non-JSON catalog repeat the steps of the parametrized wrong-shape catalog test between them.
- `test_artifact_jobs_router.py:42-62` DL 19 L. _foreign_keys_on and _MemStore are pasted again, identical to the library and bridge router tests. Copy: `test_artifact_library_router.py:44`.
- `test_artifact_library_router.py:80-91` DL 11 L. The DomainError and RequestValidationError test handlers are identical to those in the jobs and bridge harnesses. Copy: `test_artifact_jobs_router.py:77`.
- `test_artifacts_router.py:54-74` DL 18 L. _foreign_keys_on plus an in-memory SQLite _MemStore, copied from other router tests. Copy: `test_agent_history_router.py:84`.
- `test_budget_lifecycle.py:82-109` DL 20 L. Second local Budgets fake with the same two methods and long docstrings. Copy: `test_budget_lifecycle.py:26`.
- `test_budget_lifecycle.py:135-161` DL 20 L. Third local Budgets fake; only close_for_cancelled_job differs, by raising RuntimeError. Copy: `test_budget_lifecycle.py:26`.
- `test_budget_lifecycle.py:255-283` DL 20 L. Fourth local Budgets fake that records stops and releases like the first one. Copy: `test_budget_lifecycle.py:26`.
- `test_chat_environments_postgres.py:36-55` DL 14 L. Disposable PostgreSQL schema fixture: create schema, engine with search_path, create_all, drop schema. Copy: `test_chat_image_deletion_postgres.py:35`.
- `test_chat_media.py:55-78` DL 24 L. _foreign_keys_on plus _SQLiteJobStore, the same code as _MemStore under another name. Copy: `test_artifacts_router.py:54`.
- `test_chat_sandbox_route.py:210-220` DL 10 L. test_a_long_setup_does_not_block_other_requests defines the same one-reply turn and builds the same app again. Copy: `test_chat_sandbox_route.py:165`.
- `test_chat_schedule_turns.py:2010-2022` DL 11 L. _CodexHelpers defines a second fake subagent catalog and patches it over the one that _helper_world just installed. Copy: `test_chat_schedule_turns.py:1559`.
- `test_chat_share_router.py:592-604` RT 13 L. test_transfer_stops_the_chat_sandbox checks that a transfer stops the chat's runner. Copy: `test_chat_share_router.py:1826`.
- `test_chat_share_router.py:961-971` RT 11 L. test_editor_may_not_edit_or_regenerate checks the editor's 403 by calling the private _turn_owner. Copy: `test_chat_share_router.py:1089`.
- `test_chat_share_router.py:1260-1325` DL 55 L. test_a_running_turn_takes_its_mark_back hand-builds a row lock and locked write, persist, claim, read and release helpers. Copy: `test_chat_share_router.py:1367`.
- `test_chat_share_router.py:1693-1714` DL 14 L. The write_then_raise closure, its failed event and its monkeypatch are copied word for word in two adjacent tests. Copy: `test_chat_share_router.py:1653`.
- `test_chat_title_route.py:213-245` RT 15 L. Three tests post the same message and assert the same result: cut title kept, empty title event, one meter call.
- `test_claude_code_turn_route.py:158-576` DL 28 L. The same recording fake_turn (append kwargs, yield one done event) is written at 158, 285, 376 and 566. Copy: `test_claude_code_turn_route.py:285`.
- `test_code_validation_router.py:397-417` RT 21 L. test_validate_code_gepa_accepts_metric_with_correct_dot_access posts the same metric interface and sample row as the test above it. Copy: `test_code_validation_router.py:372`.
- `test_connectors_providers.py:79-116` DL 38 L. _StreamCtx and _parquet_bytes are copies of the helpers in test_connectors_router.py (lines 480 and 494). Copy: `test_connectors_router.py:480`.
- `test_connectors_providers.py:616-627` DL 12 L. _github_state starts OAuth and parses the state, which _start_oauth(client, 'github')['state'][0] already does. Copy: `test_connectors_providers.py:848`.
- `test_connectors_providers.py:630-639` OA 10 L. _OAUTH_APP_SETTINGS maps each provider to its own name, and a separate test checks that its keys equal OAUTH_PROVIDERS.
- `test_connectors_router.py:59-70` DL 12 L. _MemStore, an in-memory SQLite RemoteDBJobStore, is defined again here and in other router tests, including test_agent_history_router.py:94. Copy: `test_admin_dashboard_router.py:36`.
- `test_connectors_router.py:1642-1652` DL 10 L. The local refuse closure that raises a hosted_link DomainError is written twice. Copy: `test_connectors_router.py:1597`.
- `test_continuous.py:931-942` RT 12 L. test_only_switched_on_roles_change asserts only the reflection model changed and no task model exists. Copy: `test_continuous.py:2698`.
- `test_continuous.py:1946-1958` RT 10 L. The plan-cycle setup_in_total test is copied with one extra setup line for wallet billing on. Copy: `test_continuous.py:1908`.
- `test_continuous.py:2651-2660` RT 10 L. test_a_repository_run_with_cases_can_enable_a_plan checks only that the standard incumbent is eligible and can enable. Copy: `test_continuous.py:593`.
- `test_continuous.py:2685-2711` RT 22 M. test_a_scheduled_check_reruns_a_repository_run_from_its_best_patch repeats the better-model test on the same incumbent. Copy: `test_continuous.py:759`.
- `test_continuous.py:2838-2850` RT 13 L. test_a_worker_with_an_old_lease_changes_nothing repeats the stale-lease test. Copy: `test_continuous.py:2195`.
- `test_converters.py:255-280` RT 16 L. Bare optimization_type key, both-keys and neither-key tests repeat earlier cases of overview_to_base_fields. Copy: `test_converters.py:213`.
- `test_dataset_library_router.py:41-52` DL 11 L. In-memory SQLite _MemStore(RemoteDBJobStore) is defined again in this file. Copy: `test_share_router.py:30`.
- `test_dataset_links.py:48-84` DL 36 L. _MemStore and _app_for (library router, auth override, DomainError handler) repeat the sibling file's code. Copy: `test_dataset_library_router.py:41`.
- `test_dataset_share_router.py:41-79` DL 25 L. _MemStore and the app factory with the DomainError envelope handler are copied again. Copy: `test_dataset_library_router.py:41`.
- `test_datasets_router.py:317-335` RT 16 L. Two single-case /datasets/validate warning tests sit above a parametrized test of the same rule. Copy: `test_datasets_router.py:351`.
- `test_datasets_router.py:473-484` DL 11 L. Another copy of the in-memory SQLite _MemStore. Copy: `test_dataset_library_router.py:41`.
- `test_deleted_account_sessions_postgres.py:73-92` DL 14 L. full_database repeats the create-schema, yield and drop-schema body of the database fixture. Copy: `test_deleted_account_sessions_postgres.py:52`.
- `test_deleted_account_sessions_postgres.py:117-152` DL 36 L. _jwt hand-builds an HS256 session JWT, as the SQLite sibling file does. Copy: `test_deleted_account_sessions.py:66`.
- `test_desktop_link.py:322-335` RT 14 L. test_whoami_returns_the_profile_picture seeds image_url and reads it through whoami. Copy: `test_desktop_link.py:338`.
- `test_desktop_link.py:429-451` RT 10 L. The production and staging callback URL tests run the same accept, mismatch and match steps. Copy: `test_desktop_link.py:441`.
- `test_desktop_link.py:969-981` NL 13 L. The test builds the whole app to assert that the removed package-registry routes answer 404.
- `test_desktop_link_postgres.py:164-188` DL 14 L. full_database repeats the schema setup and teardown of the database fixture above it. Copy: `test_desktop_link_postgres.py:140`.
- `test_desktop_link_postgres.py:308-329` DL 21 L. The test inlines the full PKCE authorize and code exchange. Copy: `test_desktop_link_postgres.py:258`.
- `test_desktop_link_postgres.py:548-569` DL 12 L. _authorize repeats the PKCE generation and authorize body of _approve. Copy: `test_desktop_link_postgres.py:211`.
- `test_docs_agent_router.py:581-590` RT 10 L. test_answer_spend_is_recorded stubs usage and price, then reads the budget counter. Copy: `test_docs_agent_router.py:437`.
- `test_docs_agent_router.py:869-881` DL 12 L. A second local _Broken LM class raises RuntimeError on every call. Copy: `test_docs_agent_router.py:735`.
- `test_generalist_approval_choices.py:652-666` DL 14 L. Local _Registry class that records the decision is copied verbatim between two confirm-route tests. Copy: `test_generalist_approval_choices.py:498`.
- `test_generalist_checkout_charge.py:305-330` DL 14 L. _plain_turn rebuilds the same app, auth override, POST body and status check as _post. Copy: `test_generalist_checkout_charge.py:121`.
- `test_generalist_persistence.py:88-109` DL 21 L. Hand-written HS256 JWT signer _sign. Copy: `test_auth.py:41`.
- `test_generalist_persistence.py:1212-1225` RT 14 L. test_edit_finds_the_edited_turn_when_the_chat_shows_an_unsaved_turn stores three turns and edits the middle one, exactly like the basic edit test. Copy: `test_generalist_persistence.py:994`.
- `test_generalist_persistence.py:1294-1319` RT 18 L. Edit refused by model routing, then retried: same flow and assertions as the edit refused by the balance gate. Copy: `test_generalist_persistence.py:1170`.
- `test_generalist_persistence.py:1366-1379` RT 10 L. Retry after a routing crash duplicates the retry after a routing 422; both only call _refused_send_then_retry with another exception. Copy: `test_generalist_persistence.py:1355`.
- `test_generalist_persistence.py:1437-1462` RT 26 L. New edit after a 402 edit, sent with regenerate and the edit target, repeats the first half of the refused-middle-edit test. Copy: `test_generalist_persistence.py:1402`.
- `test_generalist_persistence.py:1834-1904` RT 53 L. Pi-turn stop test repeats the whole turn/source/stopped_context/wrapper scaffold of test_a_stopped_turn_stores_its_last_context_state; only one extra context_usage event differs. Copy: `test_generalist_persistence.py:1724`.
- `test_generalist_persistence.py:3348-3368` RT 21 L. test_attach_failure_fails_the_send stubs attach_media_to_chat to raise 404 and checks that no message is stored. Copy: `test_generalist_persistence.py:3391`.
- `test_generalist_persistence.py:3411-3435` RT 25 L. test_file_deleted_during_an_edit_keeps_the_old_turns repeats the foreign=False case of the failed-edit test, with the same _delete_before_attach helper. Copy: `test_generalist_persistence.py:3262`.
- `test_github_create_route.py:173-202` DL 23 L. _host_user_api and _host_linked_client copy _github_user_api and _linked_client for GitLab. Copy: `test_github_create_route.py:25`.
- `test_grant_access.py:39-50` DL 11 L. _MemStore, an in-memory SQLite RemoteDBJobStore, is defined again in this file. Copy: `test_share_router.py:30`.
- `test_hardening_router.py:202-211` RT 10 L. test_every_key_has_english_copy checks that five literal keys exist in ENGLISH_MESSAGES.
- `test_hardening_router.py:683-771` DL 35 L. Three tests post a scorer whose model carries different credential or endpoint keys, then repeat the same row, body and read assertions. Copy: `test_hardening_router.py:713`.
- `test_lab_logos.py:119-129` RT 11 L. The Thinking Machines test serves 404 for both icons and expects 404 after two fetches. Copy: `test_lab_logos.py:152`.
- `test_llm_metering_helpers.py:46-106` DL 23 L. _deplete repeats _fund with zero cents, and the funded-account test seeds the same BillingCustomerModel row inline again. Copy: `test_llm_metering_helpers.py:60`.
- `test_llm_metering_helpers.py:174-429` DL 38 L. Seven tests repeat a ten-line comprehension that drains stream_with_llm_metering with the same store, username and description. Copy: `test_llm_metering_helpers.py:202`.
- `test_local_hosted_link_router.py:379-389` DL 11 L. The nested missing() fake repeats missing_scutil(): both raise FileNotFoundError(args[0]). Copy: `test_local_hosted_link_router.py:306`.
- `test_local_hosted_link_router.py:416-431` NL 16 L. test_deleted_relay_route_answers_404 posts to a removed route and expects 404. Line 124 does the same in the hidden-routes test.
- `test_local_hosted_proxy_router.py:450-466` RT 17 L. test_double_encoded_desktop_path_is_refused only asserts safe_path("%64esktop/v1/whoami") is False. Copy: `test_local_hosted_proxy_router.py:365`.
- `test_local_mode.py:547-567` RT 21 L. test_uncoded_setup_failure_is_not_dropped checks a failed setup check with no message_code. Copy: `test_local_mode.py:503`.
- `test_local_mode.py:765-790` DC 26 L. Helpers _engine_setup and _stored_proposer serve only the ignored-engine-row tests.
- `test_local_mode.py:810-821` RT 12 L. test_local_agent_turn_with_no_model_stays_empty runs engine_agent_model with three key states and an old engine row. Copy: `test_agent_engine.py:92`.
- `test_local_mode.py:824-864` TF 41 L. Two proposer tests assert that stored proposer keys are a subset of BlackboxProposer.model_fields.
- `test_local_mode.py:867-879` RT 13 L. test_old_client_plan_shares_are_ignored submits a run with the removed plan_shares field. Copy: `backend/core/models/tests/test_blackbox.py:640`.
- `test_local_openrouter_key.py:321-347` RT 27 L. test_empty_pick_runs_on_the_saved_key is parametrized over old engine rows that routing never reads. Copy: `test_local_openrouter_key.py:231`.
- `test_local_workspace_router.py:35-45` DL 10 L. The DomainError exception handler that mirrors the app envelope is defined inline in the client fixture. Copy: `test_local_mcp_router.py:66`.
- `test_mcp_oauth.py:103-114` DL 12 L. _domain_error_json is another copy of the test DomainError handler. Copy: `test_desktop_link.py:99`.
- `test_mcp_oauth.py:440-512` DL 16 L. The authorization_code token request body is written out in each code test, and again in _tokens (211) and the CIMD flow test (716). Copy: `test_mcp_oauth.py:211`.
- `test_mcp_proxy.py:66-95` DL 16 L. _app and the api fixture copy the ones in test_mcp_connections, including the DomainError handler. Only the proxy router and a params field differ. Copy: `test_mcp_connections.py:39`.
- `test_model_catalog.py:43-113` TF 71 L. Five tests build CatalogModel, CatalogProvider and ModelCatalogResponse, then read back the same defaults, values, empty lists and list order.
- `test_model_catalog.py:116-395` DL 55 L. Most get_catalog tests repeat full LiteLLM cost entries (mode, provider, zero costs, token limits) and the same three monkeypatch lines.
- `test_models_router.py:59-85` RT 12 L. Two GET /models tests patch the same catalog function and check only shape and echoed fields.
- `test_models_router.py:128-138` RT 11 L. Empty-catalog test patches the catalog with empty lists and asserts that empty lists return.
- `test_models_router.py:182-195` DL 13 L. The _FakeResp context-manager class is copied into a second test, with only the body differing. Copy: `test_models_router.py:145`.
- `test_observability_metrics.py:237-268` RT 20 L. Model pending-reason logging test repeats the Vercel pending-reason test with another reconciler and log prefix. Copy: `test_observability_metrics.py:155`.
- `test_optimization_deletion_packs.py:463-474` RT 12 L. Unfinished hardening job keeps the pack, tested for waiting_review and preflight at age zero. Copy: `test_optimization_deletion_packs.py:525`.
- `test_optimization_replay.py:173-184` DL 11 L. Test client re-declares the DomainError envelope handler; the same nested handler exists in 27 places under core/api/tests. Copy: `test_optimization_repository.py:183`.
- `test_optimization_repository.py:667-684` DL 15 L. The fake_zip stand-in for patched_repo_zip is written twice with the same docstring and zip write. Copy: `test_optimization_repository.py:613`.
- `test_optimization_restart.py:24-65` DL 38 L. _REPO_PAYLOAD, _RepoJobStore, store fixture and client fixture are copied line for line. Copy: `test_optimization_resume.py:28`.
- `test_preflight_locale.py:206-233` RT 22 L. Setup fallback text test repeats the fixed-English-text test with other messages. Copy: `test_preflight_locale.py:137`.
- `test_preflight_locale.py:262-283` RT 15 L. Sandbox budget text test is a near copy of the spending limit text test. Copy: `test_preflight_locale.py:235`.
- `test_preflight_stream.py:123-136` DL 10 L. App build, auth override and the /wizard/preflight/stream post are written out in all three tests. Copy: `test_preflight_locale.py:74`.
- `test_remote_mcp.py:394-419` RT 10 L. Two tests build the same spec and expect contract.metric_model_declaration. Only metric_code differs. Copy: `test_remote_mcp.py:408`.
- `test_remote_mcp_repo.py:497-546` NL 50 L. Three tests for the retired pre-SKY-746 contract and repository key names, with key names built from parts to hide them.
- `test_repo_judge.py:1139-1151` DL 12 L. _final_rows builds its own count query over WizardPreflightModel by budget and scope. Copy: `backend/core/api/repo_judge.py:1053`.
- `test_repo_judge.py:1275-1292` DL 14 L. charge_late writes out reserve, mark_dispatched and mark_pending by hand. Copy: `test_repo_judge.py:1619`.
- `test_repo_judge.py:1316-1333` DL 14 L. hold_late writes out the same reserve, dispatch and pending sequence. Copy: `test_repo_judge.py:1619`.
- `test_repo_judge.py:1452-1469` DL 14 L. A second charge_late, identical to the one at line 1275. Copy: `test_repo_judge.py:1275`.
- `test_repo_judge.py:1512-1526` DL 14 L. crash() writes out reserve and mark_dispatched by hand. Copy: `test_repo_judge.py:1619`.
- `test_repo_judge.py:1857-1871` DL 14 L. The dispatched fixture defines its own score() that runs _REAL_SCORE over a fake staged scorer. Copy: `test_repo_judge.py:1030`.
- `test_repo_judge.py:2312-2332` DL 18 L. _resume repeats _open with one extra argument, resume_id. Copy: `test_repo_judge.py:2175`.
- `test_repo_judge.py:2340-2363` DL 22 L. The test inlines the fail-once patch, the failed open, the id lookup and the pending-row assertion. Copy: `test_repo_judge.py:2381`.
- `test_repo_submit.py:386-412` DL 23 L. The staged-dataset evaluation test inlines the capturing preflight stub, the router mount and the request body. Copy: `test_repo_submit.py:543`.
- `test_run_setup_chat.py:42-53` DL 11 L. Another private copy of the in-memory SQLite _MemStore subclass of RemoteDBJobStore. Copy: `test_admin_dashboard_router.py:36`.
- `test_secret_request_flow.py:157-180` RT 18 L. The no-host card test repeats the whole saved-secret flow: browser_saves, card run, persistence and leak checks. Copy: `test_secret_request_flow.py:134`.
- `test_setup_draft_postgres.py:206-233` RT 21 M. The existing-free-row lease race repeats the new-chat lease race: same lock closure, threads and assertions. Copy: `test_setup_draft_postgres.py:175`.
- `test_setup_draft_postgres.py:236-259` RT 24 M. The cached-row take-over test runs the same steps and assertions as the SQLite router test of the same name. Copy: `test_setup_draft_router.py:590`.
- `test_share_router.py:30-41` DL 11 L. _MemStore, the in-memory SQLite RemoteDBJobStore, is defined locally. Copy: `test_usage_router.py:31`.
- `test_share_router.py:251-296` RT 22 L. test_member_viewer_sees_owner and test_member_editor_sees_owner are the same test with another name and role. Copy: `test_share_router.py:275`.
- `test_share_router.py:578-609` RT 14 L. The viewer and editor 'cannot manage sharing' tests are identical except for the member and role. Copy: `test_share_router.py:595`.
- `test_share_router.py:752-774` RT 10 L. The signed-in stranger tests for editor and viewer links differ only in the role. Copy: `test_share_router.py:765`.
- `test_shared_with_me_router.py:33-44` DL 11 L. Another verbatim copy of _MemStore. Copy: `test_share_router.py:30`.
- `test_steer_pending_error.py:1-29` RT 25 L. A separate file tests the 429 for the eleventh pending steer. Copy: `test_steer_router.py:64`.
- `test_steer_router.py:48-131` DL 10 L. Five tests repeat the same store, monkeypatch, FastAPI, router and bypass_auth setup. Copy: `test_steer_router.py:70`.
- `test_submissions_router.py:142-159` DL 16 L. The full repository run body is written again; only the engine id differs from the empty-wallet test. Copy: `test_submissions_router.py:106`.
- `test_submissions_router.py:186-198` OA 10 L. _FakeJobStore.__init__ takes job_count, storage_used and storage_quota, which no test sets.
- `test_submissions_router.py:340-361` DC 22 L. _FakeJobStore.list_jobs is never called.
- `test_submissions_router.py:408-423` DC 16 L. _FakeJobStore.delete_staged_dataset is never called.
- `test_submissions_router.py:548-558` NL 11 L. test_retired_submit_endpoints_are_gone asserts that three deleted routes return 404 or 405.
- `test_submissions_router.py:667-678` NL 12 L. Test that the removed proposer_runtime query parameter is ignored.
- `test_telemetry_router.py:37-48` DL 11 L. Another verbatim copy of _MemStore. Copy: `test_share_router.py:30`.
- `test_unified_submit.py:17-42` RT 26 L. test_a_retired_dspy_optimizer_is_410 and its one-use _submit helper repeat the /optimize 410 check. Copy: `test_submissions_router.py:530`.
- `test_wizard_router.py:125-136` RT 11 L. test_a_stale_artifact_kind_is_ignored checks that a removed request key is dropped. Copy: `test_wizard_router.py:290`.
- Small: `mocks.py` 203-205 DC 3, 418-419 NW 2; `test_account_data.py` 2804-2807 DL 3, 2938-2946 DL 8; `test_account_security.py` 49-58 DL 9; `test_accounts.py` 276-286 RT 9; `test_agent_chat_compaction.py` 1287-1301 DL 6, 1612-1624 DL 9; `test_agent_engine.py` 64-70 DC 7; `test_agent_settings_router.py` 284-288 RT 4; `test_alerts.py` 133-145 TF 4, 277-284 TF 4; `test_app_integration.py` 252-260 RT 9, 347-351 RT 5; `test_chat_environments_postgres.py` 63-74 DL 9; `test_chat_lock_order_postgres.py` 660-672 DL 8; `test_chat_sandbox_route.py` 165-183 DL 8; `test_chat_title_route.py` 383-390 DL 7; `test_connectors_providers.py` 1226-1229 TF 4; `test_connectors_router.py` 1479-1486 DL 5; `test_continuous.py` 854-855 TF 2, 1020-1028 TF 9, 3031-3036 DL 5; `test_datasets_router.py` 453-457 TF 5; `test_desktop_link.py` 1238-1245 RT 8, 1518-1526 DL 7; `test_experience.py` 70-74 NL 5, 161-167 NL 7; `test_generalist_approval_choices.py` 858-859 TF 2; `test_generalist_checkout_charge.py` 34-43 OA 9; `test_generalist_persistence.py` 2151-2158 DL 7, 2197-2204 DL 7, 3305-3314 DL 8, 3531-3535 OT 3; `test_github_create_route.py` 205-258 OA 3; `test_hardening_router.py` 658-661 RT 4; `test_local_cli_usage.py` 74-76 RT 3; `test_local_mode.py` 374-378 DL 4; `test_mac_agent_wallet.py` 102-117 RT 7, 122-132 DL 5; `test_mcp_connections.py` 612-620 RT 9; `test_mcp_proxy.py` 616-620 DL 4; `test_model_catalog.py` 38-42 RT 5; `test_models_router.py` 212-212 OT 1; `test_optimization_deletion_packs.py` 167-175 RT 9, 303-310 RT 8; `test_optimization_repository.py` 1050-1081 OA 2; `test_optimization_resume.py` 305-308 DL 3, 480-494 RT 9; `test_optimizations_router.py` 28-29 NW 2, 67-71 TF 5, 556-563 RT 8, 607-613 RT 7; `test_optimizer_catalog.py` 38-39 OT 1; `test_preflight_engine_readiness.py` 278-282 DL 5; `test_preflight_locale.py` 157-159 DL 2; `test_protected_submissions.py` 724-726 DL 2, 847-856 DL 9, 888-897 DL 9, 1162-1171 DL 9, 1264-1273 DL 9, 1277-1285 DL 8, 1600-1602 DL 2; `test_quota.py` 3-5 CR 3, 28-32 RT 5, 50-58 RT 9; `test_remote_mcp_repo.py` 1419-1435 RT 7, 2011-2022 OA 5; `test_remote_mcp_routes.py` 69-75 DL 6; `test_repo_judge.py` 971-982 RT 9, 1600-1606 DL 6, 2693-2706 DL 9; `test_router_helpers.py` 50-54 TF 5; `test_run_sync.py` 355-357 TF 3; `test_run_sync_postgres.py` 57-71 DL 9; `test_share_router.py` 612-618 RT 7; `test_steer_router.py` 21-32 OA 5; `test_suggest_model.py` 72-75 TF 4; `test_telemetry_router.py` 203-270 RT 8; `test_unified_submit.py` 43-52 RT 4

### `backend/core/billing` (1,508 lines)

- `__init__.py:10-73` DC 19 L. The package re-exports names that no code outside billing imports from it: FloatStatus, FundingResult, both sweeper classes, check_float, notify_low_float, fund_issuing_once, read_account_balance_cents, LedgerRow, WalletSnapshot, VaultSnapshot.
- `daytona_usage.py:67-76` DL 10 L. _whole has the same body as _positive_int in the sibling usage modules. Copy: `hyperbrowser_usage.py:110`.
- `daytona_usage.py:272-294` DL 20 M. Reserve-or-adopt lease slice, settled check, pin, mark_dispatched, unpin and dispatch_claimed block. Copy: `vercel_usage.py:533`.
- `daytona_usage.py:524-549` NW 26 L. DaytonaUsage.confirm, extend and settle only call the same operation on the reservation passed in.
- `e2b_usage.py:126-149` DL 20 M. Copy of the reserve, lease check, pin and claim block. Copy: `blaxel_usage.py:172`.
- `e2b_usage.py:341-366` NW 26 L. E2BUsage.confirm, extend and settle only forward to the reservation.
- `hf_sandbox_usage.py:216-239` DL 20 M. Reserve, pin and claim block copied from the other provider reservations. Copy: `vercel_usage.py:533`.
- `hf_sandbox_usage.py:353-363` DL 11 L. pending(): identical body. Copy: `blaxel_usage.py:270`.
- `hf_sandbox_usage.py:365-401` DL 12 M. fail(): copy of the release-or-pending logic. Copy: `blaxel_usage.py:282`.
- `hf_sandbox_usage.py:494-522` NW 29 L. HfSandboxUsage.confirm, extend and settle only forward to the reservation; extend forwards to a method that always raises.
- `hyperbrowser_usage.py:72-81` DL 10 L. _seconds(): identical round-up to whole seconds, minimum one. Copy: `blaxel_usage.py:73`.
- `hyperbrowser_usage.py:194-216` DL 20 M. Reserve, pin and claim block, line for line equal to the HF copy. Copy: `hf_sandbox_usage.py:216`.
- `hyperbrowser_usage.py:302-312` DL 11 L. pending(): identical body. Copy: `blaxel_usage.py:270`.
- `hyperbrowser_usage.py:302-347` DL 24 M. pending() and fail() repeat the HF reservation's methods: state check, unsent or absent key and reason, reject, unpin, fall back to pending. Copy: `hf_sandbox_usage.py:353`.
- `hyperbrowser_usage.py:349-404` DL 26 M. Measured-time settle, copied from the same flow. Copy: `blaxel_usage.py:322`.
- `hyperbrowser_usage.py:444-472` NW 29 L. HyperbrowserUsage.confirm, extend and settle only forward to the reservation; extend forwards to a method that always raises.
- `issuing_float.py:222-282` DL 40 M. _cooldown_allows, notify_funding_problem and _deliver_email copy the OpenRouter float alert functions. Copy: `openrouter_float.py:225`.
- `issuing_float.py:285-343` DL 38 M. IssuingFundingSweeper repeats OpenRouterFloatSweeper: interval floor, thread start and stop, advisory-lock leader check and loop. Copy: `openrouter_float.py:371`.
- `kernel_usage.py:65-74` DL 10 L. _positive_int(): identical body. Copy: `hyperbrowser_usage.py:110`.
- `kernel_usage.py:219-241` DL 19 M. Reserve, pin and claim block; only the word browser replaces sandbox. Copy: `vercel_usage.py:533`.
- `kernel_usage.py:282-313` DC 32 L. KernelUsageReservation.extend is implemented, but its own docstring says the Kernel provider never calls it.
- `kernel_usage.py:492-520` NW 29 L. KernelUsage.confirm, extend and settle only forward to the reservation.
- `langsmith_usage.py:164-186` DL 20 M. Reserve, pin and claim block, equal to the HF copy. Copy: `hf_sandbox_usage.py:216`.
- `langsmith_usage.py:388-413` NW 26 L. LangSmithUsage.confirm, extend and settle only forward to the reservation.
- `mcp_oauth_client.py:385-394` NW 10 L. connections_engine() only returns _db().
- `mcp_oauth_client.py:1786-1803` DC 10 L. finish_connection composes redeem_handle and complete_connection.
- `metering.py:32-42` NW 11 L. _normalize_model_key only returns canonical_model_id(model).
- `metering.py:89-124` DC 10 L. debit_at_fallback_price parameters token_sources_by_model, optimization_id and settlement_key, with their docs and forwarding.
- `modal_usage.py:74-83` DL 10 L. _seconds(): identical round-up to whole seconds, minimum one. Copy: `blaxel_usage.py:73`.
- `modal_usage.py:155-456` DL 70 H. ModalUsageReservation and ModalUsage copy the Hyperbrowser reservation and adapter almost line for line. Copy: `hyperbrowser_usage.py:166`.
- `modal_usage.py:183-205` DL 19 M. Copy of the reserve, lease check, pin and claim block. Copy: `blaxel_usage.py:172`.
- `modal_usage.py:287-297` DL 11 L. pending(): identical body. Copy: `blaxel_usage.py:270`.
- `modal_usage.py:299-332` DL 16 M. fail(): release an unsent or refused create, otherwise keep the hold pending. Copy: `blaxel_usage.py:282`.
- `modal_usage.py:334-385` DL 28 M. Measured-time settle: cap at funded lifetime, warn, price, convert, settle, unpin, pending on error. Copy: `blaxel_usage.py:322`.
- `model_gateway.py:771-794` DC 24 L. Handler._capability_request serves requests for bound capabilities.
- `model_gateway.py:993-1040` DC 48 L. bind_capability and _capability_refusal, the generic capability registry.
- `model_gateway.py:1159-1171` DL 12 L. _token_connectors repeats the constant-time token scan of _mcp_relay over a parallel dict. Copy: `model_gateway.py:1107`.
- `mosaic_usage.py:237-260` DL 18 M. Copy of the reserve, lease check, pin and claim block. Copy: `blaxel_usage.py:172`.
- `mosaic_usage.py:366-376` DL 11 L. pending(): identical body. Copy: `blaxel_usage.py:270`.
- `novita_usage.py:46-59` DL 14 L. _usd(): identical per-second CPU and memory price formula. Copy: `e2b_usage.py:41`.
- `novita_usage.py:131-154` DL 18 M. Copy of the reserve, lease check, pin and claim block. Copy: `blaxel_usage.py:172`.
- `novita_usage.py:380-437` DL 45 M. Adapter class methods quote, reserve, confirm, extend and settle only forward to the quote function and reservation. Copy: `e2b_usage.py:309`.
- `openrouter_quotes.py:536-583` DL 22 M. price_decision_request repeats the routing copy, endpoint selection, max_price capping, routing pinning and evidence building of price_embedding_request. Copy: `openrouter_quotes.py:430`.
- `pricing.py:197-209` DC 13 L. model_token_costs is a tuple wrapper on model_token_prices that only tests call.
- `prime_usage.py:249-272` DL 18 M. Copy of the reserve, lease check, pin and claim block. Copy: `blaxel_usage.py:172`.
- `protected_execution.py:49-63` NW 15 L. trusted_user_image only returns in_repository(image, repository).
- `responses_adapter.py:243-258` DL 12 L. responses_receipt repeats the SSE block split, data-line join, JSON parse and non-dict skip from responses_failure. Copy: `responses_adapter.py:204`.
- `runloop_usage.py:265-287` DL 17 M. Reserve or accept lease slice, check fingerprint, reject settled, pin, claim dispatch, unpin on refusal. Copy: `vercel_usage.py:538`.
- `runloop_usage.py:552-577` DC 26 M. RunloopUsage.confirm, extend and settle adapter methods, which only forward to the reservation.
- `runta_usage.py:77-86` DL 10 L. _seconds(): identical round-up to whole seconds, minimum one. Copy: `blaxel_usage.py:73`.
- `runta_usage.py:118-127` DL 10 L. _positive_int(): identical body. Copy: `hyperbrowser_usage.py:110`.
- `runta_usage.py:195-217` DL 17 M. Same reserve, lease-slice check, pin and claim block as the other provider reservations. Copy: `runloop_usage.py:265`.
- `runta_usage.py:325-335` DL 11 L. pending(): identical body. Copy: `blaxel_usage.py:270`.
- `runta_usage.py:337-370` DL 13 M. fail(): copy of the release-or-pending logic. Copy: `blaxel_usage.py:282`.
- `runta_usage.py:464-492` DC 29 M. RuntaUsage.confirm, extend and settle adapter methods, which only forward to the reservation.
- `sail_usage.py:446-469` DL 18 M. Same reserve, lease-slice check, pin and claim block as the other provider reservations. Copy: `runloop_usage.py:265`.
- `sail_usage.py:709-726` DC 10 M. SailUsageReservation.settle, the synchronous asyncio.run variant.
- `sail_usage.py:766-791` DC 26 M. SailUsage.confirm, extend and settle adapter methods, which only forward to the reservation.
- `sbx_usage.py:142-164` DL 18 M. Copy of the reserve, lease check, pin and claim block. Copy: `blaxel_usage.py:172`.
- `sbx_usage.py:347-372` DC 26 M. SbxUsage.confirm, extend and settle adapter methods, which only forward to the reservation.
- `service.py:229-279` OA 13 L. _test_grant_target returns only 'staging' or None, and _is_test_account takes that single value as a target parameter.
- `service.py:526-565` NW 13 L. platform_fee_cents_for_usage ignores its argument and always returns 0; run_cost_cents still partitions BYOK rows to add that zero.
- `superserve_usage.py:81-90` DL 10 L. _seconds(): identical round-up to whole seconds, minimum one. Copy: `blaxel_usage.py:73`.
- `superserve_usage.py:81-131` DL 20 L. _seconds and _positive_int are private copies of helpers that other provider usage modules also define. Copy: `hyperbrowser_usage.py:72`.
- `superserve_usage.py:122-131` DL 10 L. _positive_int(): identical body. Copy: `hyperbrowser_usage.py:110`.
- `superserve_usage.py:169-421` DL 45 H. SuperserveUsageReservation repeats the reserve/claim, sent, stopped, extend, _evidence, pending, fail and settle flow of BlaxelUsageReservation; diff shows mostly provider names, strings and a size check differ. Copy: `blaxel_usage.py:144`.
- `superserve_usage.py:197-219` DL 18 M. Copy of the reserve, lease check, pin and claim block. Copy: `blaxel_usage.py:172`.
- `superserve_usage.py:322-332` DL 11 L. pending(): identical body. Copy: `blaxel_usage.py:270`.
- `superserve_usage.py:334-366` DL 12 M. fail(): copy of the release-or-pending logic. Copy: `blaxel_usage.py:282`.
- `vercel_usage.py:533-558` DL 20 M. Copy of the reserve, lease check, pin and claim block. Copy: `blaxel_usage.py:172`.
- Small: `budgets.py` 1705-1713 DL 8; `byok_vault.py` 84-88 DL 4, 290-300 DC 4, 788-796 DC 3 M, 1230-1249 DC 5 M, 1341-1344 DL 3; `e2b_usage.py` 248-252 IC 4 M; `hf_sandbox_usage.py` 107-114 IC 8, 216-238 DL 3 M; `hyperbrowser_usage.py` 97-105 IC 8, 226-229 DC 4; `mcp_oauth_client.py` 1774-1782 DL 4, 1865-1866 IC 2, 1911-1912 NL 1; `modal_usage.py` 212-218 OA 5; `model_dispatch.py` 1112-1112 NL 1 M; `model_gateway.py` 1193-1207 DL 6, 1326-1333 DC 8; `operation_pricing.py` 95-98 DC 4; `pricing.py` 227-235 DL 4 M; `run_usage.py` 373-485 OA 4; `runta_usage.py` 228-233 DC 6; `service.py` 1495-1505 DL 8, 2253-2261 DL 5; `usage_tags.py` 24-24 OT 1

### `backend/core/billing/tests` (1,926 lines)

- `test_artifact_budget.py:310-321` RT 11 L. test_a_byok_call_has_no_skynet_model_fee makes one BYOK call under a 1-cent cap and checks zero spend. Copy: `test_artifact_budget.py:350`.
- `test_blaxel_usage.py:33-88` DL 40 L. The markup fixture, funded SQLite ledger fixture, _runtime and _operation helpers are repeated in the provider usage test files. Copy: `test_modal_usage.py:37`.
- `test_budgets.py:524-536` RT 13 L. Test that a settle on an artifact budget writes the "Artifact: AI help" ledger description. Copy: `test_artifact_budget.py:190`.
- `test_budgets.py:605-621` RT 14 L. test_a_wizard_budget_leaves_setup_out_of_its_limit repeats the 60-cent setup settle, attach and available_cents == 100 check of the SKY-925 test. Copy: `test_budgets.py:501`.
- `test_budgets_postgres.py:262-285` DL 12 L. The importlib spec, two None asserts, module_from_spec and exec_module sequence is written four times to load four migrations.
- `test_budgets_postgres.py:630-679` RT 22 L. Three fenced late-settle floor tests run the same two settles and expect 'cannot decrease'; only the scope and wallet amounts differ.
- `test_budgets_postgres.py:845-864` RT 20 L. Sequential PostgreSQL copy of the test that a later budget_reached stop keeps the user's stop reason. Copy: `test_budgets.py:732`.
- `test_byok_bridge.py:49-128` DL 14 L. The SimpleNamespace view/resolved/vault stub and ProviderKeyVault monkeypatch are written out in each submit-and-worker test. Copy: `test_byok_bridge.py:71`.
- `test_byok_bridge.py:110-134` RT 21 L. test_foreign_namespace_is_native_at_submit_and_worker copies test_together_slash_model_at_submit_and_worker, with the same stub vault, calls and api_key assertion. Copy: `test_byok_bridge.py:89`.
- `test_byok_bridge.py:200-215` RT 13 L. test_inject_applies_custom_api_base_and_params repeats the custom-connection injection that the next test also proves. Copy: `test_byok_bridge.py:218`.
- `test_byok_bridge.py:407-456` NL 48 M. A helper and three tests prove the retired allowed_models column is ignored by inject, attach, enforce and novelty.
- `test_byok_catalog.py:266-290` NL 25 L. test_mac_app_catalog_ignores_a_stored_allowed_models_list tests that a retired column does not filter the catalog.
- `test_byok_catalog.py:324-340` TF 17 M. test_custom_catalog_is_scoped_to_the_authenticated_account asserts an empty catalog for Bob in hosted mode.
- `test_byok_routing_modes.py:107-209` DL 25 L. _mark_unverified, _store_byok_only and _store_fallback are the same open-row, set-one-column, commit helper. Copy: `test_byok_routing_modes.py:167`.
- `test_byok_routing_modes.py:212-222` RT 11 L. test_a_stored_fallback_flag_acts_like_a_plain_key duplicates the vault suite's test_a_stored_fallback_flag_has_no_effect. Copy: `test_byok_vault.py:1099`.
- `test_byok_routing_modes.py:660-743` NL 74 M. Four tests exercise a managed-first route followed by a fallback key, a candidate order the product no longer creates.
- `test_byok_vault.py:1115-1125` RT 11 L. test_a_mode_change_clears_a_stored_fallback_flag repeats test_a_strict_mode_clears_a_stored_fallback_flag. Copy: `test_byok_routing_modes.py:240`.
- `test_daytona_usage.py:32-106` DL 36 L. _at_cost_markup, database and _runtime copied. The range also holds the local clock fixture, which stays. Copy: `test_blaxel_usage.py:32`.
- `test_daytona_usage.py:304-324` RT 17 L. test_usage_api_transport_error_falls_back_to_measured_time copies the parametrized fallback test with a raising handler. Copy: `test_daytona_usage.py:293`.
- `test_decision_dispatch.py:52-95` DL 34 L. The markup fixture, funded SQLite database fixture and _runtime helper are copied again. Copy: `test_daytona_usage.py:32`.
- `test_e2b_usage.py:28-66` DL 34 L. The markup fixture, funded SQLite database fixture and _runtime helper are copied from the Daytona tests. Copy: `test_daytona_usage.py:32`.
- `test_env_connectors.py:615-758` DL 45 L. Six echo-redaction tests spell out the full judge-host relay_request call. Copy: `test_env_connectors.py:761`.
- `test_hf_sandbox_usage.py:46-90` DL 32 L. Markup fixture, ledger fixture and _runtime are copied. Only the wallet balance and the budget total differ. Copy: `test_hyperbrowser_usage.py:32`.
- `test_hf_sandbox_usage.py:46-90` DL 13 L. _at_cost_markup, database and _runtime copied. Copy: `test_blaxel_usage.py:32`.
- `test_hyperbrowser_usage.py:32-74` DL 38 L. _at_cost_markup, database and _runtime copied. Copy: `test_blaxel_usage.py:32`.
- `test_kernel_usage.py:34-76` DL 38 L. _at_cost_markup, database and _runtime copied. Copy: `test_blaxel_usage.py:32`.
- `test_kernel_usage.py:361-371` RT 10 L. test_server_error_on_create_keeps_the_hold has the same body as test_uncertain_create_failure_keeps_the_hold, with statuses 502 and 503. Copy: `test_kernel_usage.py:320`.
- `test_langsmith_usage.py:58-108` DL 34 L. _at_cost_markup, database and _runtime copied. The range also holds the local clock fixture, which stays. Copy: `test_blaxel_usage.py:32`.
- `test_local_customer_id.py:84-96` DL 11 L. Creates an isolated PostgreSQL schema, binds an engine to it with search_path, yields it, then drops the schema. Copy: `test_grant_test_credit.py:108`.
- `test_mcp_broker.py:291-307` RT 12 M. test_connector_tokens_reach_only_tool_paths checks only model_forwarder.
- `test_mcp_oauth_client.py:1485-1495` RT 10 L. test_cimd_needs_an_https_app_url has the same body as test_a_local_app_url_is_never_a_client_document, with http://localhost:3000. Copy: `test_mcp_oauth_client.py:1553`.
- `test_mcp_oauth_client.py:1770-1780` RT 11 L. test_invalid_grant_on_refresh_sets_needs_auth repeats the second half of test_a_refused_refresh_asks_for_a_new_sign_in. Copy: `test_mcp_oauth_client.py:946`.
- `test_mcp_oauth_client.py:2142-2156` DL 11 L. The 14-line block that inserts a dataset McpServerConnectionModel row for alice is written again. Copy: `test_mcp_oauth_client.py:2103`.
- `test_mcp_oauth_client.py:2339-2349` DL 10 L. The test patches the Notion preset inline, starts the sign-in and parses the callback by hand. Copy: `test_mcp_oauth_client.py:2419`.
- `test_model_batch.py:201-215` RT 12 L. test_lost_batch_is_not_deleted repeats the full setup of test_lost_batch_holds_coverage: same provider answers, ticking clock and 250 s deadline. Copy: `test_model_batch.py:149`.
- `test_model_gateway_transport.py:242-326` DL 18 L. Four adjacent tests each define a capturing provider, close gateway._client and install a new MockTransport client. The same block recurs in later tests of this file. Copy: `test_model_gateway_transport.py:215`.
- `test_model_gateway_transport.py:451-466` RT 10 L. test_shinka_preflight_rejects_openai_custom_novelty copies the whole body of the preceding parametrized novelty rejection test and adds only base_url. Copy: `test_model_gateway_transport.py:432`.
- `test_model_gateway_transport.py:551-573` RT 23 L. test_native_bare_slash_model_is_not_stripped sends a slash-named Together model and checks that the name is unchanged. Copy: `test_model_gateway_transport.py:576`.
- `test_model_gateway_transport.py:1790-1803` DL 11 L. A second nested unlinked() token source with a full docstring only raises DomainError, as in the previous test. Copy: `test_model_gateway_transport.py:1748`.
- `test_model_gateway_transport.py:1961-1990` DL 15 L. The nested respond handler rebuilds the fake hosted MCP proxy: handshake, initialize result, tools/list roster and transport patch. Copy: `test_model_gateway_transport.py:1859`.
- `test_model_gateway_transport.py:2963-2987` RT 17 L. The test that skips recording a budget refusal repeats the previous test, with the same nested _Route class, route injection and try/finally. Copy: `test_model_gateway_transport.py:2937`.
- `test_model_gateway_transport.py:3492-3505` TF 14 L. The test that a gateway with no recorder writes no run call reads store.list_calls("job-1", ""), a candidate id that is never written.
- `test_model_gateway_transport.py:4370-4382` RT 13 L. The root mailbox reach test runs the same call as the test above and checks the 0700 responses folder again. Copy: `test_model_gateway_transport.py:4356`.
- `test_model_gateway_transport.py:4963-4976` DL 10 L. _LateSession, _StreamSession and _ParallelSession each add the same files dict and an init and write_files that fill it. Copy: `test_model_gateway_transport.py:4673`.
- `test_model_gateway_transport.py:5153-5170` RT 12 M. The answer-folder failure test uses mkdir_code=1 for sudo and guest mailboxes, as the tests at 4385 and 4818 already do. Copy: `test_model_gateway_transport.py:4385`.
- `test_mosaic_usage.py:114-156` DL 38 L. _at_cost_markup, database and _runtime copied. Copy: `test_blaxel_usage.py:32`.
- `test_mosaic_usage.py:382-391` RT 10 L. test_a_box_with_another_shape_is_not_confirmed checks only that confirm raises for a 4 vCPU, 8192 MB box. Copy: `test_mosaic_usage.py:394`.
- `test_novita_usage.py:29-71` DL 38 L. _at_cost_markup, database and _runtime copied. Copy: `test_blaxel_usage.py:32`.
- `test_openrouter_float.py:155-178` RT 12 L. Four tests check that read_account_balance_cents returns None on a transport error, non-2xx, missing keys and a non-object body.
- `test_openrouter_float.py:238-251` RT 11 L. The below-floor notify test repeats the balances and calls of the warns-below-floor and quiet-when-covered tests. Copy: `test_openrouter_float.py:197`.
- `test_openrouter_keys.py:202-225` RT 13 L. Three mint-failure tests (HTTP 500, missing secret, network error) have the same body and expect None.
- `test_openrouter_quotes.py:189-251` RT 25 L. The fast and ultrafast endpoint tests each build a two-endpoint catalog and make the same default/chosen assertions. Copy: `test_openrouter_quotes.py:219`.
- `test_prime_usage.py:39-77` DL 34 L. _at_cost_markup, database and _runtime copied. Copy: `test_blaxel_usage.py:32`.
- `test_protected_dispatch.py:214-235` RT 17 L. The native-Anthropic and custom-BYOK tests have the same body and assert the same unmarked content. Copy: `test_protected_dispatch.py:189`.
- `test_protected_dispatch.py:673-698` RT 10 L. The dropped-connection and in-progress Responses tests share the same dispatch and the same pending-hold assertions. Copy: `test_protected_dispatch.py:688`.
- `test_protected_dispatch.py:788-824` RT 28 L. The Responses 402 refusal test repeats the chat 402 refusal test with the same three cases and nearly the same assertions. Copy: `test_protected_dispatch.py:759`.
- `test_protected_execution.py:28-59` DL 26 L. _Gateway fake is the same class as in the local-mode test file, except for the runtime and parent_hosts recording. Copy: `test_protected_execution_local.py:69`.
- `test_runloop_usage.py:39-81` DL 38 L. _at_cost_markup, database and _runtime copied. Copy: `test_blaxel_usage.py:32`.
- `test_runloop_usage.py:366-407` DL 20 L. The nested refuse() stub that raises RuntimeError('ledger down') is defined again in two tests, after a first copy at line 216. Copy: `test_runloop_usage.py:216`.
- `test_runta_usage.py:32-74` DL 38 L. _at_cost_markup, database and _runtime copied. Copy: `test_blaxel_usage.py:32`.
- `test_sail_usage.py:61-99` DL 35 L. Copied _at_cost_markup, database and _runtime setup; only the SQLite file name differs. Copy: `test_runloop_usage.py:39`.
- `test_sail_usage.py:643-654` RT 11 L. 'Body that is not JSON is read again' has the same body as 'body that does not decode is read again'. Copy: `test_sail_usage.py:378`.
- `test_sail_usage.py:839-852` RT 10 L. Test repeats begin_create, release and the pending check of the cancelled-create test, only to add two evidence asserts. Copy: `test_sail_usage.py:825`.
- `test_sbx_usage.py:49-87` DL 35 L. Copied _at_cost_markup, database and _runtime setup; only the SQLite file name differs. Copy: `test_runloop_usage.py:39`.
- `test_service.py:188-539` DL 80 L. Many tests repeat the 10-line 'with Session: add BillingCustomerModel, commit' block that the _seed_customer helper almost does. Copy: `test_service.py:100`.
- `test_service.py:479-491` RT 13 L. Spendable is zero for a row with zero grant and zero balance. Copy: `test_service.py:305`.
- `test_service.py:527-542` RT 16 L. 'Managed run still charges full cost' debits a funded wallet and compares with cents_for_usage. Copy: `test_service.py:215`.
- `test_service.py:1835-1853` RT 19 L. test_retired_checkout_route_and_wallet_plan_are_absent asserts that a deleted route, schema, field and method do not exist.
- `test_superserve_usage.py:39-96` DL 21 L. _at_cost_markup, database and _runtime copied. The range also holds the local clock fixture, which stays. Copy: `test_blaxel_usage.py:32`.
- `test_superserve_usage.py:64-96` DL 30 L. The funded-wallet database fixture and the _runtime helper are the same as in the Vercel usage tests, except for the SQLite file name. Copy: `test_vercel_usage.py:73`.
- `test_vercel_usage.py:67-105` DL 33 L. _at_cost_markup, database and _runtime copied. Copy: `test_blaxel_usage.py:32`.
- `test_wizard_preflight.py:594-614` RT 17 L. test_preflight_accepts_openai_custom_endpoint copies the accept-BYOK test body and differs only in api_base. Copy: `test_wizard_preflight.py:514`.
- `test_wizard_preflight.py:617-643` RT 27 L. test_preflight_accepts_together_bare_slash_model repeats the accepted-provider test with one more Together model. Copy: `test_wizard_preflight.py:514`.
- Small: `test_byok_routing_modes.py` 331-337 IC 7, 647-655 DL 7; `test_byok_upstreams.py` 109-111 TF 3; `test_byok_vault.py` 127-132 RT 6, 135-142 RT 8, 381-386 RT 6, 482-485 TF 4, 977-985 RT 8; `test_e2b_usage.py` 28-66 DL 5; `test_grant_test_credit.py` 435-444 RT 7; `test_hyperbrowser_usage.py` 32-74 DL 5; `test_local_customer_id.py` 132-135 TF 4, 179-185 RT 7; `test_mcp_broker.py` 225-229 RT 2 M, 392-397 DL 5, 414-418 TF 5, 488-493 DL 5, 913-918 DL 5, 967-972 DL 5, 1028-1033 DL 5; `test_mcp_oauth_client.py` 2404-2408 DL 4; `test_model_batch.py` 231-242 DL 9; `test_model_reconciliation.py` 451-461 DL 9, 498-506 RT 9; `test_mosaic_usage.py` 114-156 DL 5; `test_novita_usage.py` 29-71 DL 5; `test_openrouter_keys.py` 129-148 RT 8; `test_pricing.py` 213-218 RT 6; `test_prime_usage.py` 39-77 DL 5, 242-246 RT 5; `test_protected_dispatch.py` 740-756 DL 9; `test_protected_execution.py` 155-163 TF 9; `test_protected_execution_local.py` 200-205 RT 5; `test_provider_routing.py` 248-256 OA 5, 307-309 TF 3; `test_run_usage.py` 301-318 RT 8, 347-351 TF 5, 404-408 TF 5, 411-414 RT 4, 430-434 RT 5; `test_runloop_usage.py` 39-81 DL 5, 268-274 RT 7; `test_sail_usage.py` 61-99 DL 4; `test_sbx_usage.py` 49-87 DL 4; `test_service.py` 127-132 TF 6; `test_superserve_usage.py` 39-46 DL 7; `test_wizard_preflight.py` 364-376 DL 8, 487-495 OA 6

### `backend/core/connectors` (361 lines)

- `base.py:93-103` DC 11 L. split_location splits a bucket location into container and path.
- `github.py:596-613` DL 16 L. read_repo_file decodes bytes, flags NUL or invalid UTF-8, and builds the viewer dict inline. Copy: `gitlab.py:603`.
- `github.py:696-710` DL 11 M. _repo_files fetches the recursive HEAD tree and filters blobs itself, also rebuilding the repository URL. Copy: `github.py:360`.
- `github_create_repo.py:37-47` NW 11 L. _name_conflict only returns existing_repository(...) is not None.
- `github_create_repo.py:217-250` DL 30 L. The GitHub-only create_repository_with_files repeats check, create, push and CreatedRepository. Copy: `repo_hosts.py:189`.
- `github_publish.py:242-260` DC 19 M. The effects branch of push_version re-invokes the function through StepEffects.once.
- `github_publish.py:415-429` DC 15 M. The _effect_name helper builds effect keys.
- `github_publish.py:538-553` DC 16 M. The effects branch of push_candidates repeats all arguments in a recursive call.
- `github_publish.py:716-731` DC 16 M. The effects branch of open_pull_request round-trips through asdict and PublishedChange.
- `gitlab.py:445-456` NW 12 L. repository_tree only forwards secret.access_token to tree_entries.
- `huggingface.py:59-338` DL 110 M. A second copy of the OAuth flow: TokenSet, _require_oauth, build_authorize_url, parse_state, _token_request, exchange_code, refresh_tokens and current_token. Copy: `oauth.py:91`.
- `pruning.py:129-178` DC 50 L. _index and _build_index, the background folder index. Its state (_indexes, _building, INDEX_TTL_SECONDS), the call at lines 78-80 and docstring lines 11-14 go too.
- `pruning.py:248-276` DC 29 M. _has_importable, the breadth-first folder walk, with the list_limit lookup and PROBE_LISTINGS_PER_FOLDER.
- Small: `github.py` 68-89 DL 8, 596-613 DL 2; `pruning.py` 68-69 DC 2; `transport.py` 250-253 DL 3

### `backend/core/connectors/tests` (115 lines)

- `test_github_repo.py:58-68` DL 10 L. The _git fixture helper, with its _GIT identity flags, is copied across connector test files. Copy: `test_github_publish.py:45`.
- `test_github_repo.py:315-326` RT 12 L. test_a_relative_submodule_cannot_climb_past_the_host calls _host_submodule with cases the table test already covers. Copy: `test_github_repo.py:252`.
- `test_github_repo.py:706-806` RT 45 M. The GitLab submodule sign-in test repeats the GitHub test's setup, fake lookup, try/finally and assertions. Copy: `test_github_repo.py:583`.
- `test_github_repo.py:1237-1254` DL 14 L. Inline recording_git wrapper that records each git environment. Copy: `test_github_publish.py:765`.
- Small: `test_dataset_mcp.py` 334-341 RT 8; `test_env_file.py` 129-133 RT 5; `test_github_create_repo.py` 298-306 OA 8; `test_github_publish.py` 428-434 DL 6; `test_github_repo.py` 339-347 DL 7

### `backend/core/local` (226 lines)

- `cli_catalog.py:158-202` DC 44 M. cli_model_arg is used only by tests. current_cli_slug also has no production caller outside it.
- `cli_login_folders.py:1019-1028` DL 10 L. `_shell_quote` implements POSIX single-quote escaping by hand.
- `cli_login_folders.py:1238-1271` DC 34 L. delete_login_folder and its helper _delete_folder have no production caller.
- `cli_quota.py:1144-1163` DC 20 L. quota_age() returns the age of a served quota.
- `cli_token_usage.py:341-350` DL 10 L. _is_number() repeats the type check that _finite() already does. Copy: `cli_token_usage.py:198`.
- `folder_tree.py:299-311` NW 12 L. _name_kept(name) only returns `not is_private_name(name)`.
- `local_mcp.py:1558-1567` DC 10 L. LocalMcpManager.server_view has no production caller.
- `shell_integration.py:156-165` DL 10 L. _quote reimplements shell single-quote escaping by hand. Copy: `shell_integration.py:141`.
- `skills_sync.py:211-224` NL 14 L. _same_folder accepts a list `[device, inode]` that an 'older version' saved for the folder.
- Small: `claude_code.py` 68-76 NW 7; `cli_accounts.py` 612-616 DL 4; `cli_login_folders.py` 1348-1387 OA 5; `cli_models.py` 92-124 IC 1; `cli_token_usage.py` 725-727 IC 1, 1828-1834 DL 6; `codex_cli.py` 17-23 NW 7; `git_access.py` 54-54 DC 1, 246-251 DL 5; `keychain.py` 52-52 DC 1, 276-285 DL 8; `local_mcp.py` 268-271 DC 2, 485-498 DL 5; `skills_sync.py` 347-352 NL 4; `vault_key.py` 62-85 OA 5 M

### `backend/core/local/chat_providers` (589 lines)

- `acp_registry.py:703-713` NW 11 L. `Catalog.installed_any_version` only returns `bool(self.installed_versions(agent))`.
- `acp_registry.py:1028-1037` DL 10 L. `_record` is a copy of the helper in acp.py. Copy: `acp.py:222`.
- `antigravity.py:610-620` NW 10 L. Method permission_question only forwards to the module function user_question, which has no other caller.
- `claude.py:3339-3352` NW 10 L. _rate_limit only type-checks rate_limit_info and forwards to _limit_notice, which has no other caller.
- `codex.py:670-681` OA 11 L. _persistence returns ACCEPT_FOR_SESSION or None for one substring test, and only elicitation_response calls it.
- `codex.py:1028-1098` DL 71 M. CodexChatSession copies _send, _request, _read_stdout, _read_stderr, plus _failure and _wait_exit at 2037-2055, from AcpChatSession. Copy: `acp.py:1558`.
- `codex.py:2037-2055` DL 17 L. _failure and _wait_exit are identical to the copies in the other stdio adapters. Copy: `acp.py:2332`.
- `fx.py:176-212` DL 28 L. _option and permission_outcome repeat acp._option_id, select_option and _outcome. Copy: `acp.py:413`.
- `fx.py:285-314` DL 28 L. file_changes() re-implements acp.tool_changes(): the same structured_changes loop and unified diff. Copy: `acp.py:652`.
- `fx.py:817-889` DL 73 M. The fx session copies _send, _request, _read_stdout, _read_stderr, plus _failure and _wait_exit at 1443-1461. Copy: `acp.py:1558`.
- `fx.py:1443-1461` DL 17 L. _failure and _wait_exit are copied verbatim from the Codex adapter. Copy: `codex.py:2037`.
- `muse.py:583-666` DL 60 M. MuseChatSession copies _send, _request, _read_stdout, _read_stderr, plus _failure and _wait_exit at 1267-1285. _command (626-638) is its own and stays. Copy: `acp.py:1558`.
- `muse.py:1267-1285` DL 17 L. _failure and _wait_exit are copied verbatim from the Codex adapter. Copy: `codex.py:2037`.
- `pi.py:1063-1086` OA 24 L. _is_list and _is_dict are documented functions that only call isinstance, used solely as the shape argument of _rpiv_decoded.
- `pi.py:1385-1514` DL 42 M. PiChatSession copies _send (1385), _read_stdout (1488), _read_stderr (1508), _failure and _wait_exit (2371-2389). Copy: `acp.py:1558`.
- Small: `acp.py` 1511-1511 OT 1; `acp_registry.py` 1132-1138 DC 6; `claude.py` 227-228 NL 1, 2677-2689 DL 5, 2692-2703 DL 8, 3878-3911 DL 8 M; `codex.py` 2281-2290 DL 8; `fx.py` 127-133 DL 7, 285-314 DL 2, 454-457 DL 3, 1036-1046 DL 8, 1369-1378 OA 8, 1530-1547 DL 9 M, 1532-1541 DL 8; `muse.py` 1267-1285 DL 2, 1386-1401 DL 8, 1386-1402 DL 1 M, 1389-1397 DL 8; `opencode.py` 691-701 DL 9, 1405-1406 NL 2, 1689-1698 DL 2, 1690-1698 DL 8; `pi.py` 1144-1164 DL 8, 1259-1264 OA 6, 2506-2515 DL 2, 2507-2515 DL 8; `provider_choices.py` 124-131 DL 7; `registry.py` 59-67 IC 7

### `backend/core/local/tests` (760 lines)

- `test_chat_provider_antigravity.py:175-196` RT 18 L. test_auto_asks_for_what_agys_own_review_passes_on repeats Auto-mode disposition cases of test_flavor_dispositions. Copy: `test_chat_provider_acp.py:1100`.
- `test_chat_provider_claude.py:2022-2036` RT 14 L. test_fork_argv is the turns=0, fork=True case of test_rollback_and_fork_argv. Copy: `test_chat_provider_claude.py:1948`.
- `test_chat_provider_claude.py:2820-2849` RT 23 L. test_a_kept_cli_with_a_system_line_before_the_answer_starts_cold repeats the stale-turn test statement for statement. Copy: `test_chat_provider_claude.py:2760`.
- `test_chat_provider_claude.py:3833-3851` RT 12 L. test_a_changed_code_mode_switch_replaces_the_kept_cli repeats test_a_turn_with_other_options_starts_cold with code_mode in place of model. Copy: `test_chat_provider_claude.py:2423`.
- `test_chat_provider_claude.py:3854-3870` RT 12 L. test_a_spare_with_the_other_code_mode_stays_parked repeats test_a_spare_with_other_options_stays_parked. Copy: `test_chat_provider_claude.py:2246`.
- `test_chat_provider_codex.py:1861-1963` RT 85 M. Switch-off snapshot test: its text rows, approvals, argv and thread config repeat the text-events, approval round-trip and per-mode launch tests. The own=True axis writes a config.toml that the fake CLI never reads. Copy: `test_chat_provider_codex.py:648`.
- `test_chat_provider_fx.py:374-393` DL 19 L. _run() has the same body as the codex tests' _run(). Copy: `test_chat_provider_codex.py:526`.
- `test_chat_provider_fx.py:454-467` RT 14 L. test_a_slash_command_reaches_fx_as_typed checks that a slash command with a system prompt goes out without the instructions block. Copy: `test_chat_provider_fx.py:1239`.
- `test_chat_provider_muse.py:316-339` DL 21 L. _log and _calls are byte-for-byte copies of the fx test helpers; the codex, opencode, pi and acp test files also define a _log. Copy: `test_chat_provider_fx.py:337`.
- `test_chat_provider_muse.py:341-359` DL 18 L. _run() copies the codex tests' _run(), with the prompt fixed to 'hi'. Copy: `test_chat_provider_codex.py:526`.
- `test_chat_provider_opencode.py:1008-1026` RT 16 L. Copied-messages fork test runs the same text turn with the same fork and rollback=1 cases as test_rollback_and_fork_copy_the_session. Copy: `test_chat_provider_opencode.py:1517`.
- `test_chat_provider_opencode.py:1037-1053` DL 15 L. read_then_stop wrapper around session._wait_for_command, with its docstring, copied word for word. Copy: `test_chat_provider_opencode.py:463`.
- `test_chat_provider_pi.py:496-512` DL 16 L. _run() copies the codex tests' _run(), with the prompt fixed to 'hi'. Copy: `test_chat_provider_codex.py:526`.
- `test_chat_provider_pi.py:1841-1858` DL 14 L. Recorder and hand-built session state (_in_turn, _catalog, _config, _subagent_calls, _turn_args) copied from the previous test. Copy: `test_chat_provider_pi.py:1806`.
- `test_chat_provider_pi.py:1924-1939` RT 15 L. Offer-order test runs the same delegate turn as test_subagent_offer_matches_the_remote_schema and re-checks that one offer went out. Copy: `test_chat_provider_pi.py:1651`.
- `test_chat_provider_pi.py:2098-2107` DL 10 L. Nested reply() dialog recorder plus its monkeypatch, copied again in the failed-subagent test. Copy: `test_chat_provider_pi.py:1806`.
- `test_chat_provider_pi.py:2258-2289` DL 20 L. Second real-Pi test repeats the scripted server start, scratch HOME, models.json, work folder, SessionConfig and shutdown. Copy: `test_chat_provider_pi.py:2185`.
- `test_chat_provider_pi.py:2650-2668` RT 19 L. Switch-off test runs the default 'text' scenario and checks the same tool rows and launch args/env as earlier tests. Copy: `test_chat_provider_pi.py:591`.
- `test_chat_provider_pi.py:2671-2691` DL 18 L. _typed runs one turn and collects events, as _run does, but with a custom prompt and a timeout. Copy: `test_chat_provider_pi.py:496`.
- `test_cli_catalog.py:51-67` RT 17 L. Two tests check only cli_model_arg: slug mapping and refusal of unknown slugs.
- `test_cli_login_folders.py:853-865` RT 13 L. test_delete_stops_the_sign_in_and_removes_the_master checks only delete_login_folder.
- `test_cli_quota.py:353-370` RT 18 L. test_quota_age_counts_from_the_good_read_not_from_its_reuse checks quota_age.
- `test_cli_quota.py:385-427` DL 15 L. Two tests of a read that spans a cache drop repeat the blocking reader, thread, start, release and join scaffold. Copy: `test_cli_quota.py:407`.
- `test_cli_quota.py:738-753` DL 16 L. _fake_claude is the same helper as _fake_agy: it patches read_with_login with a fixed ExecResult. Copy: `test_cli_quota.py:629`.
- `test_folder_tree.py:186-204` RT 18 L. The source-id vector test builds the same seven-file folder and asserts the same SHARED_VECTOR_ID as the next test's 'before' check. Copy: `test_folder_tree.py:205`.
- `test_git_access.py:812-821` RT 10 L. test_method_for_is_only_the_mac_apps_github_choice repeats checks made by the parametrized sign-in test below it. Copy: `test_git_access.py:830`.
- `test_hosted_link.py:119-131` RT 13 L. test_link_returns_to_the_app_url checks the default callback and a finished link again. Copy: `test_hosted_link.py:84`.
- `test_hosted_link.py:796-810` RT 12 L. test_unknown_access_token_refreshes_and_retries has the same flow and assertions as test_token_expired_answer_refreshes_once. Copy: `test_hosted_link.py:410`.
- `test_provider_background_tasks.py:333-377` RT 45 L. test_a_prompt_that_fails_after_the_turn_is_logged_once repeats test_a_prompt_that_fails_after_the_end_of_its_turn_is_logged_once. Copy: `test_provider_background_tasks.py:158`.
- `test_server_icons.py:207-217` DC 11 L. Sync handle_request on the fake Transport, with the httpx.BaseTransport base.
- `test_skills_sync.py:2450-2465` DL 15 L. A hand-written os.rename wrapper that fails for .git repeats the _at_rename helper of the same file. Copy: `test_skills_sync.py:2189`.
- `test_skills_sync.py:2551-2569` DL 12 L. The handle wrapper that appends a file to the /files answer is a near copy of the one in the refused-path test. A third variant at line 1031 edits the /sync answer. Copy: `test_skills_sync.py:1783`.
- Small: `test_antigravity_listing.py` 222-232 DL 4; `test_app_terminal.py` 111-118 RT 8; `test_background_contract.py` 777-784 DL 7; `test_chat_provider_acp.py` 313-317 DL 5, 672-677 DL 5, 1195-1199 TF 5, 1720-1726 DL 7; `test_chat_provider_claude.py` 519-539 DL 8; `test_chat_provider_codex.py` 848-870 DL 8, 862-870 DL 8; `test_chat_provider_fx.py` 721-743 DL 8, 735-743 DL 8; `test_chat_provider_muse.py` 930-952 DL 8; `test_chat_provider_pi.py` 1164-1172 DL 8; `test_cli_account_quota.py` 293-300 TF 8; `test_cli_accounts.py` 519-525 DL 6; `test_cli_catalog.py` 68-71 TF 4; `test_cli_commands.py` 336-343 RT 8; `test_cli_login_folders.py` 448-451 DL 3; `test_cli_quota.py` 371-376 RT 6; `test_hosted_link_postgres.py` 83-92 DL 7; `test_local_mcp.py` 1132-1134 CR 3; `test_provider_usage.py` 273-281 DC 9; `test_server_icons.py` 119-127 DC 9; `test_skills_sync.py` 650-652 DC 3, 2189-2198 OA 3

### `backend/core/models` (96 lines)

- `__init__.py:83-208` DC 24 L. Twelve re-exports have no user: BLACKBOX_OPTIMIZERS, OptimizerFamily, WORKFLOW_MODULE_NAME, WorkflowNodeTrace, WorkflowEdge, WorkflowField, WorkflowNodePosition and five Workflow*Node classes. Each has an import line and an __all__ line.
- `constants.py:1-12` OA 11 L. A whole module with an eight-line docstring holds one constant, HEALTH_STATUS_OK = "ok". It belongs beside HealthResponse in infra.py.
- `submissions.py:49-64` NL 16 M. A before-validator on WorkflowDryRunRequest maps the retired execution_runtime value 'worker' to 'vercel'.
- `workflow.py:450-476` DL 27 L. _require_acyclic runs Kahn's algorithm and raises the same cycle error that workflow_topological_order raises. Copy: `workflow.py:408`.
- Small: `analytics.py` 147-175 DC 7 M; `blackbox.py` 1035-1043 NL 6 M; `unified.py` 44-60 DC 4; `workflow.py` 25-25 DC 1

### `backend/core/models/tests` (723 lines)

- `test_analytics.py:1-212` TF 212 L. Whole file builds Pydantic models that have no validators, then asserts the declared defaults or the values just passed in.
- `test_dataset.py:19-64` TF 38 L. TargetColumnProfile, InputColumnProfile and DatasetProfile construction tests, apart from the negative unique_values test at 30-33.
- `test_dataset.py:75-106` TF 32 L. DatasetProfile with nested targets and SplitPlan round trip assert the values just passed in.
- `test_dataset.py:120-156` TF 37 L. ProfileDatasetRequest and ProfileDatasetResponse tests echo constructor values and a None default.
- `test_health_models.py:1-55` TF 55 L. Five tests store values in HealthResponse and QueueStatusResponse and read the same values back.
- `test_optimization_primitives.py:25-46` RT 22 L. A parametrized member-to-value test and a StrEnum subclass test for OptimizationStatus. Copy: `test_optimization_primitives.py:11`.
- `test_optimization_primitives.py:152-169` RT 10 L. Four tests of normalized_identifier that differ only in the slash position.
- `test_optimizations.py:42-68` TF 27 L. Minimal-construction, pinned-default and column_mapping-persists tests on OptimizationStatusResponse.
- `test_optimizations.py:143-249` TF 107 L. Default and round-trip tests for summary metrics, pagination, counts, cancel, delete, bulk and payload responses.
- `test_results.py:1-36` TF 36 L. LMStageStats defaults and an LMActivity model_dump/model_validate cycle.
- `test_submissions.py:1-24` TF 24 L. The only test asserts that name and description default to None.
- `test_telemetry.py:13-49` TF 31 L. ProgressEvent and JobLogEntry construction tests echo their inputs and defaults; the required-timestamp test at 35-38 can stay.
- `test_validation.py:22-65` RT 44 L. Signature-only, metric-only, both-blocks, sample_row default and optimizer_name default tests.
- `test_validation.py:84-115` TF 32 L. Four ValidateCodeResponse tests set errors, warnings or signature_fields and read them back.
- Small: `test_blackbox.py` 529-534 RT 6, 728-733 RT 5; `test_optimization_primitives.py` 104-119 RT 5

### `backend/core/notifications` (45 lines)

- `dispatch.py:172-198` OA 27 L. _notify repeats all nine parameters and the docstring of notify, and only notify calls it inside a try block.
- `native.py:74-85` DL 10 L. _payload builds a Delivery from a NotificationModel row field by field. Copy: `dispatch.py:46`.
- Small: `channels.py` 49-134 DL 3; `run_watcher.py` 124-140 DC 2, 136-138 IC 3

### `backend/core/notifications/tests` (134 lines)

- `test_comms.py:62-78` RT 13 L. test_send_mail_logs_warning_on_smtp_error repeats the same failing sender setup as the test above it. Copy: `test_comms.py:50`.
- `test_dispatch.py:349-359` RT 11 L. test_released_held_email_is_dropped_when_read_first repeats the read-during-hold drop with the real email channel. Copy: `test_dispatch.py:153`.
- `test_native_postgres.py:50-74` DL 18 L. _migrated_engine helper and module-scoped engine fixture copied between the two Postgres test modules. Copy: `test_inbox_postgres.py:43`.
- `test_native_postgres.py:77-96` RT 20 L. test_engine_setup_uses_the_test_url_when_remote_db_url_points_elsewhere is copied verbatim in both Postgres notification test files. Copy: `test_inbox_postgres.py:70`.
- `test_preferences.py:69-102` RT 34 L. Two Chrome-default tests: one re-reads DEFAULT_GRID cells, the other stores opt-outs and checks the overlay. Copy: `test_preferences.py:44`.
- `test_run_watcher.py:249-262` TF 14 L. test_store_without_claim_support_sends_nothing sends only one PROGRESS_BASELINE event with empty metrics.
- `test_slack.py:111-121` DL 11 L. In-memory SQLite engine fixture wired as the notification store. Copy: `test_chrome_channel.py:26`.
- Small: `test_dispatch.py` 183-190 RT 8, 305-309 RT 5

### `backend/core/registry` (31 lines)

- `resolvers.py:171-198` NW 28 L. _wrap_callable wraps the target in an empty functools.partial and copies its metadata and signature back onto it.
- Small: `resolvers.py` 135-137 DC 3

### `backend/core/registry/tests` (74 lines)

- `test_resolvers.py:240-250` RT 11 L. test_resolve_module_factory_alias_all_paths_fail_error_mentions_name. Copy: `test_resolvers.py:229`.
- `test_resolvers.py:253-263` TF 11 L. Two tests assert that the hard-coded alias table strings start with 'dspy.'.
- `test_service_registry.py:86-116` RT 31 L. Three tests: snapshot updates after registration, two registries do not share state, and the duplicate check is per instance.
- Small: `test_resolvers.py` 142-146 RT 5, 168-176 RT 9, 287-293 RT 7

### `backend/core/sandbox` (1,026 lines)

- `errors.py:21-53` DC 22 L. Grading and GroupRule.grading are never read in production; only GROUP_RULES[group].retryable is used, by retry.py.
- `hooks.py:1-114` DC 114 M. The box lifecycle hook system has no subscriber: production never adds a hook or passes hooks= to a pool.
- `image_registry.py:126-258` OA 132 L. ImageRegistry Protocol repeats nine method signatures and docstrings for its single implementation, EcrRegistry.
- `image_registry.py:539-549` NW 11 L. EcrRegistry.repository_uri only returns self._uri(owner), which has the same argument, result and docstring.
- `limits.py:1-250` DC 250 M. The whole Redis slot limiter module (SlotLimiter, RedisSlotLimiter) has no production caller.
- `metering.py:125-301` DC 177 M. LeaseExhaustedError and PoolLease (reserve, take, usage_factory, close, context manager) are used only by test_metering.py.
- `pacing.py:79-97` DL 17 L. _check_positive repeats the same bool, number and finite-above-zero checks with the same error messages. Copy: `timeouts.py:45`.
- `pool.py:97-160` DC 64 M. TrialStatus, TrialClaim, TrialStore and DurableTrials support only the unused durable trial path.
- `pool.py:491-647` DC 156 M. The durable trial path (_trial_box, _return_interrupted, _finish_trial, _retry_wait) never runs in production.
- `snapshots.py:274-283` DC 10 L. SnapshotCache.expiration forwards to snapshot_expiration with the run deadline.
- `telemetry.py:63-72` DC 10 L. BoxTimings.total sums the seconds of one phase.
- `telemetry.py:75-98` DC 24 L. The context-variable output sink: use_output_sink and current_output_sink.
- `trees.py:199-230` DL 28 L. _proc_gnusparse_00, _01 and _10 repeat the body and docstring of _proc_sparse. Copy: `trees.py:188`.
- Small: `factory.py` 36-39 OT 2; `pool.py` 12-12 OT 1; `resources.py` 17-24 OA 8 M

### `backend/core/sandbox/providers` (980 lines)

- `apple_container.py:155-186` DL 20 M. The env loader, exec wrapper, kill script and marker script are the same shell programs as in the Docker provider. Copy: `docker.py:133`.
- `apple_container.py:205-240` DL 18 L. _CliResult (fields and error_line) and _kill repeat the Docker provider's versions. Copy: `docker.py:171`.
- `apple_container.py:341-352` DL 11 L. _container_name has the same body and constants as OpenShift's _pod_name. Copy: `openshift.py:239`.
- `apple_container.py:398-412` DL 15 L. _env_stream is byte-for-byte the same function as in docker.py. Copy: `docker.py:397`.
- `apple_container.py:415-429` DL 14 L. _check_path is an exact copy. Copy: `openshift.py:285`.
- `apple_container.py:454-466` DL 13 L. _label_args repeats docker.py's label-to-CLI-flag helper as a loop. Copy: `docker.py:385`.
- `apple_container.py:484-519` DL 34 L. _pump and _feed are exact copies of the Docker versions. Copy: `docker.py:447`.
- `apple_container.py:1014-1055` DL 18 M. The second half of exec (spawn, pump, deadline, stop, marker checks, result) matches Docker's line for line. Copy: `docker.py:635`.
- `blaxel.py:697-722` DL 25 L. _wait_through_cancels is an exact copy. Copy: `modal.py:878`.
- `docker.py:838-851` NW 13 L. DockerEnvironment.remove_idle_networks only forwards to the module function remove_idle_sandbox_networks.
- `ec2.py:324-383` OA 13 L. ssh_port, use_public_ip, root_volume_type and root_device_name are constructor options that nothing sets, with matching docs, fields and a root-device branch.
- `ec2.py:1577-1597` DL 20 L. _wait_through_cancels is an exact copy of the smol version: the Modal wait without the returned flag. Copy: `modal.py:878`.
- `gke.py:618-636` DL 18 L. _wait_ready is an exact copy of the OpenShift poll loop. Copy: `openshift.py:509`.
- `gke.py:668-680` DL 12 L. The pod status parse (terminal phase, waiting reasons, containers ready) is a line-for-line copy of openshift's _pod_ready. Copy: `openshift.py:547`.
- `hyperbrowser.py:446-470` DL 12 M. _reserve is an exact copy of the Modal method. Copy: `modal.py:457`.
- `hyperbrowser.py:747-772` DL 25 L. _wait_through_cancels is an exact copy. Copy: `modal.py:878`.
- `hyperbrowser.py:775-828` DL 16 M. _release_late_reservation, _keep_late_task and _finish_late_task match the Blaxel functions. Copy: `blaxel.py:725`.
- `kata.py:225-254` DL 22 L. KataEnvironment.stop repeats the inherited DockerEnvironment.stop, and _remove_shielded repeats its cancel-shield loop. Copy: `docker.py:566`.
- `kata.py:256-307` DL 20 M. KataEnvironment copies the full docker run argv of _run_box. Copy: `docker.py:981`.
- `kernel.py:1043-1058` DL 15 L. _settle_failure is an exact copy. Copy: `vercel.py:492`.
- `langsmith.py:463-487` DL 10 M. _reserve is the keep-the-late-result reserve loop that Daytona also has. Copy: `daytona.py:237`.
- `local.py:370-389` DL 18 L. _pump is the same incremental decode loop as Docker's. Copy: `docker.py:447`.
- `mosaic.py:322-337` DL 15 L. _settle_failure is an exact copy. Copy: `vercel.py:492`.
- `mosaic.py:661-684` DL 22 L. _wrap (cwd and env shell line) is an exact copy. Copy: `runloop.py:660`.
- `novita.py:531-573` DL 32 L. _kill_tagged and stop_job_sandboxes copy the E2B methods. Copy: `e2b.py:783`.
- `openshift.py:134-209` DL 48 M. _CliResult, _kill and _oc copy Docker's CLI runner, with the same deadline and cancel loop. Copy: `docker.py:171`.
- `openshift.py:268-282` DL 14 L. _env_stream is an exact copy; the _ENV_LOADER script string at line 89 is also identical. Copy: `docker.py:397`.
- `openshift.py:339-374` DL 34 L. _pump and _feed are exact copies of the Docker versions. Copy: `docker.py:447`.
- `openshift.py:675-714` DL 18 M. The second half of exec (spawn, pump, deadline, stop, marker checks, result) matches Docker's line for line. Copy: `docker.py:635`.
- `podman.py:138-191` DL 34 M. PodmanEnvironment.stop_job_sandboxes copies the whole Docker job sweep: list, rm, role count, network list, network rm. Copy: `docker.py:784`.
- `podman.py:243-305` DL 40 M. PodmanEnvironment overrides all of _start_proxy to change the network flags and message names. Copy: `docker.py:1070`.
- `podman.py:307-322` DL 14 L. _drop_egress and _remove_all are the same as the parent methods except for the missing-object marker text. Copy: `docker.py:1178`.
- `prime.py:200-215` DL 14 L. _bounded is a copy; only the provider name in the log differs. Copy: `mosaic.py:235`.
- `runloop.py:287-302` DL 15 L. _settle_failure is an exact copy. Copy: `vercel.py:492`.
- `runloop.py:305-320` DL 14 L. _bounded cleanup wait is the same function as in sail, runta, sbx and prime. Copy: `sail.py:166`.
- `runta.py:124-180` DL 30 L. _mapped and _bounded are copies of the Sail versions; only the provider name in the message differs. Copy: `sail.py:126`.
- `runta.py:165-180` DL 14 L. _bounded is a copy; only the provider name in the log differs. Copy: `mosaic.py:235`.
- `sail.py:166-181` DL 14 L. _bounded is a copy; only the provider name in the log differs. Copy: `mosaic.py:235`.
- `sbx.py:492-507` DL 14 L. _bounded cleanup wait is copied again for sbx. Copy: `runloop.py:305`.
- `smol.py:86-120` OA 13 L. The target, api_key and base_url options for Smol Cloud, with their validation, are used only by tests.
- `smol.py:458-478` DL 20 L. _wait_through_cancels is the same bounded wait, without the returned cancelled flag. Copy: `modal.py:878`.
- `superserve.py:229-244` DL 14 L. _bounded is a copy; only the provider name in the log differs. Copy: `mosaic.py:235`.
- `superserve.py:354-379` DL 25 L. _wait_through_cancels is an exact copy. Copy: `modal.py:878`.
- `superserve.py:399-417` DL 17 L. _keep and _forget repeat the background-task registry with a done-callback logger. Copy: `hyperbrowser.py:810`.
- Small: `apple_container.py` 232-240 DL 8, 484-519 DL 2; `blaxel.py` 177-181 DC 5; `daytona.py` 667-677 IC 8; `docker.py` 71-72 OT 2; `ec2.py` 1085-1086 DL 1, 1577-1597 DL 1; `hyperbrowser.py` 173-176 DC 4, 654-655 IC 2, 747-772 DL 1; `kernel.py` 231-267 DC 4; `local.py` 370-389 DL 2; `mosaic.py` 133-142 DL 9, 133-142 DL 1, 322-337 DL 1, 661-684 DL 2; `novita.py` 524-529 DL 5; `openshift.py` 149-157 DL 8, 268-282 DL 1, 339-374 DL 2; `prime.py` 133-142 DL 9, 133-142 DL 1; `runloop.py` 305-320 DL 2, 697-701 DL 4; `runta.py` 710-714 DL 4, 1011-1019 DL 7 M; `sbx.py` 492-507 DL 2, 1452-1456 DL 4; `singularity.py` 99-107 DL 8, 215-243 OA 8; `smol.py` 458-478 DL 1; `superserve.py` 354-379 DL 1; `vercel.py` 2716-2719 DL 3

### `backend/core/sandbox/tests` (1,539 lines)

- `test_box_lease.py:1402-1419` RT 18 L. test_a_reaper_ends_with_no_idle_box_and_the_next_release_starts_a_new_one repeats proven behavior. Copy: `test_box_lease.py:981`.
- `test_image_build.py:148-157` DC 10 L. FakeRegistry.pull_credentials is never called.
- `test_image_build.py:311-334` DL 20 L. FakeClock is a callable clock with a recording sync sleep, the same as _Clock in test_box_lease.py. Copy: `test_box_lease.py:95`.
- `test_limits.py:26-79` DL 30 L. _Live, _Box and _candidates copy _Tracker, _TrackedSandbox and _numbers from test_pool.py. Copy: `test_pool.py:89`.
- `test_pool.py:855-873` DL 17 L. Barrier plus meet step plus run and assert block that proves permits are reusable, copied verbatim. Copy: `test_pool.py:361`.
- `test_pool.py:1101-1116` RT 15 L. Second half of test_errors_reach_the_caller_with_their_cause rebuilds the stray-cancel iterator scenario. Copy: `test_pool.py:664`.
- `test_pool.py:1243-1254` DL 11 L. hang step that waits forever is defined again. Copy: `test_pool.py:322`.
- `test_pool.py:1411-1421` DL 11 L. Always-failing flaky step raising SandboxTransientError is defined again inside the test. Copy: `test_pool.py:533`.
- `test_pool.py:1488-1498` DL 11 L. Third copy of the always-failing flaky step. Copy: `test_pool.py:533`.
- `test_pool.py:1579-1589` DL 11 L. Fourth copy of the always-failing flaky step. Copy: `test_pool.py:533`.
- `test_provider_apple_container.py:660-670` DL 10 L. Inline short_run wrapper and late-run timing patches. Copy: `test_provider_apple_container.py:725`.
- `test_provider_blaxel.py:1028-1062` DL 25 M. Funded SQLite ledger and BudgetRuntime builder written again. Copy: `test_metering.py:47`.
- `test_provider_blaxel.py:1078-1089` OA 12 L. ledger fixture only wraps the _ledger context manager.
- `test_provider_daytona.py:532-543` RT 11 L. test_cancel_during_create_still_deletes_the_box is the one-cancel version of the second-cancel test. Copy: `test_provider_daytona.py:583`.
- `test_provider_daytona.py:1150-1173` DL 19 L. test_real_reservation_settles_a_box_that_was_never_confirmed builds the SQLite ledger inline and defines a `reserve` recorder closure. Copy: `test_provider_daytona.py:1275`.
- `test_provider_e2b.py:660-671` RT 11 L. test_dispatch_does_not_back_off_after_a_refused_connection repeats the refused-connection retry scenario. Copy: `test_provider_e2b.py:613`.
- `test_provider_e2b.py:1102-1123` OA 17 L. test_oversized_template wraps `UsageFactory.__call__` in a closure and rebinds it with `__get__` to set one error attribute. It also sets `FakeBox.size`.
- `test_provider_e2b.py:1189-1212` DL 21 L. test_budget_refusal_stops_the_renew_loop defines the `refusing` factory and starts the box inline. Copy: `test_provider_e2b.py:1219`.
- `test_provider_ec2.py:503-514` DL 10 M. The EC2 contract class overrides two contract tests only to replace `/tmp/contract` with a relative `contract` path. Copy: `test_provider_gke.py:396`.
- `test_provider_ec2.py:1704-1718` RT 11 L. test_an_unknown_launch_that_stop_keeps_or_drops_is_logged replays the unknown-launch keep-then-expire scenario only to check two log lines. Copy: `test_provider_ec2.py:1434`.
- `test_provider_gke.py:689-707` DL 16 L. The `hanging_stream` closure with its `release` and `hung` state is copied unchanged from the previous test. Copy: `test_provider_gke.py:650`.
- `test_provider_gke.py:869-975` DL 35 L. Three full-pool tests each repeat the one-worker pool, blocker, `record_kill` closure, monkeypatches and the release/shutdown cleanup. Copy: `test_provider_gke.py:869`.
- `test_provider_hyperbrowser.py:93-120` DL 23 L. Tiny fake shell for true, false, exit, echo, printenv and cat, written again. Copy: `test_provider_hf_sandbox.py:177`.
- `test_provider_hyperbrowser.py:1129-1149` DL 18 L. Funded SQLite wallet fixture: create engine, create tables, insert alice, dispose. Copy: `test_provider_hf_sandbox.py:1076`.
- `test_provider_kata.py:38-380` DL 150 M. _spec, _flag_values, _parse_env, _find, _exec_cli, the fake exec process and the subprocess patch copy the Podman test fakes. Copy: `test_provider_podman.py:40`.
- `test_provider_langsmith.py:255-283` DL 20 L. FakeBox._run reimplements the same fake shell command set, including the cat error text of the kernel fake. Copy: `test_provider_kernel.py:234`.
- `test_provider_langsmith.py:802-823` RT 14 L. Three factory tests: copied registry fields, creation outside production, and refusal in production. Copy: `test_factory.py:150`.
- `test_provider_langsmith.py:1338-1362` RT 10 L. Late-box tests for a lost connection and for a gateway 504 have the same body.
- `test_provider_local.py:238-263` RT 23 L. The one-cancel and two-cancel stop tests are the same body, with one extra sleep and cancel. Copy: `test_provider_local.py:238`.
- `test_provider_local.py:373-404` RT 23 L. The first-cancel and second-cancel spawn tests repeat the same `_slow_connect` patch, command and asserts. Copy: `test_provider_local.py:373`.
- `test_provider_modal.py:657-689` RT 14 L. test_cancel_during_start and test_repeat_cancel_during_start are the same test, with one extra cancel in the second. Copy: `test_provider_modal.py:673`.
- `test_provider_modal.py:891-912` RT 20 L. test_cancel_during_stop_still_terminates copies test_repeat_cancel_during_stop_still_terminates, with one cancel fewer. Copy: `test_provider_modal.py:812`.
- `test_provider_mosaic.py:1170-1330` DL 45 L. Five nested `factory` functions (lines 1170, 1200, 1230, 1267, 1317) build a FakeUsage and set confirm_delay or confirm_error. Copy: `test_provider_mosaic.py:1200`.
- `test_provider_mosaic.py:1542-1554` RT 12 L. The lost create without a listed box is the same scenario as the parametrized retried-create test below it. Copy: `test_provider_mosaic.py:1557`.
- `test_provider_mosaic.py:1661-1672` RT 11 L. test_an_unknown_lost_create_keeps_the_hold_pending has the same body as the rate-limited create with a failed list. Copy: `test_provider_mosaic.py:1618`.
- `test_provider_novita.py:1045-1058` RT 12 L. test_foreign_timeout_in_create repeats test_unknown_create_outcome_stays_pending line for line. Copy: `test_provider_novita.py:738`.
- `test_provider_openshift.py:354-367` DL 13 L. The `_alive(pid)` helper is a copy of the helper in the local provider tests. Copy: `test_provider_local.py:47`.
- `test_provider_prime.py:1392-1411` DL 12 L. The test defines its own create that makes a box and then refuses, although _create_then_refuse does this. Copy: `test_provider_prime.py:1343`.
- `test_provider_runloop.py:163-182` DL 18 L. The tiny shell model (true, false, exit, echo, printenv, cat, mkdir -p, 127) is written again. Copy: `test_provider_prime.py:162`.
- `test_provider_runloop.py:516-538` DL 21 L. _spec and _timeouts helpers are identical to those in the Prime, Runta, Sail and Mosaic suites. Copy: `test_provider_prime.py:454`.
- `test_provider_runta.py:146-169` DL 22 L. Another copy of the tiny shell model, with an added test -e verb. Copy: `test_provider_sail.py:137`.
- `test_provider_runta.py:433-455` DL 21 L. _spec and _timeouts helpers copied verbatim. Copy: `test_provider_prime.py:454`.
- `test_provider_runta.py:611-624` RT 12 L. Runta copy of the production-refusal and factory-load pair, plus an extra production_allowed assertion at line 611. Copy: `test_factory.py:150`.
- `test_provider_runta.py:924-947` RT 18 L. Two near-identical tests: a 422 create and a ValueError create both release the hold. Copy: `test_provider_runta.py:950`.
- `test_provider_sail.py:138-160` DL 10 M. Another copy of the tiny shell model after the cd unwrapping. Copy: `test_provider_prime.py:162`.
- `test_provider_sail.py:512-534` DL 21 L. _spec and _timeouts helpers copied verbatim. Copy: `test_provider_prime.py:454`.
- `test_provider_sail.py:537-548` RT 12 L. Sail copy of the production-refusal and factory-load pair. Line 1250 asserts production_allowed again. Copy: `test_factory.py:150`.
- `test_provider_sail.py:855-864` RT 10 L. test_a_start_timeout_terminates_the_late_box. Copy: `test_provider_sail.py:979`.
- `test_provider_sail.py:1422-1438` DL 13 L. A nested factory rebuilds the _protected factory only to set confirm_error and settle_error. Copy: `test_provider_sail.py:1227`.
- `test_provider_sail.py:1510-1525` DL 14 L. Second nested factory that only sets confirm_error on the fake reservation. Copy: `test_provider_sail.py:1422`.
- `test_provider_sail.py:1922-1961` DL 25 L. A third confirm_error factory, plus a patched final_spend that waits on a gate. Copy: `test_provider_sail.py:1187`.
- `test_provider_sail.py:2025-2043` DL 17 L. The gated slow() usage factory with its events and list repeats the previous test. Copy: `test_provider_sail.py:1979`.
- `test_provider_sail.py:2234-2244` DL 10 L. failing_pending is defined again with the same body and docstring. Copy: `test_provider_sail.py:2199`.
- `test_provider_sail.py:2279-2297` DL 16 L. Third copy of the gated slow reservation factory. Copy: `test_provider_sail.py:1978`.
- `test_provider_sail.py:2444-2462` DL 12 L. The gated slow usage factory with its two events and made list is copied between the reserve and cancel tests. Copy: `test_provider_sail.py:2342`.
- `test_provider_sbx.py:1240-1289` RT 20 L. Four tests (412, 404, 5xx, transport error) for a box that goes missing after a DELETE have the same body and the same assertions.
- `test_provider_sbx.py:1328-1358` RT 11 L. Two tests for a box that another caller already deletes share setup and all assertions. They differ only in STOP_TIMEOUT and the delete duration.
- `test_provider_sbx.py:1407-1420` DL 10 L. hanging_delete transport handler is written again almost line for line, including its docstring. Copy: `test_provider_sbx.py:1299`.
- `test_provider_singularity.py:179-194` DL 14 L. _wait_dead has the same body as _wait_until_gone in the local provider test. Copy: `test_provider_local.py:63`.
- `test_provider_smol.py:183-192` NW 10 L. _record(**kwargs) only returns SimpleNamespace(**kwargs).
- `test_provider_vercel.py:1788-1953` DL 10 L. Ten tests build client = FakeClient(log) by hand as their first line. Copy: `test_provider_vercel.py:852`.
- `test_provider_vercel.py:1938-1947` RT 10 L. test_download_after_410_halts_the_box repeats the first half of test_410_from_stopped_session_fails_without_resume. Copy: `test_provider_vercel.py:1908`.
- `test_provider_vercel.py:2020-2040` DL 14 L. The gated slow_factory with its gate, made list and original lookup is copied from the cancel-during-reserve test. Copy: `test_provider_vercel.py:1966`.
- `test_provider_vercel.py:2755-2874` DL 12 L. Three nested run_process fakes intercept the stage removal command and forward all other commands. Copy: `test_provider_vercel.py:2821`.
- `test_provider_vercel.py:3465-3475` DL 11 L. Nested until_read in test_streamed_output_is_never_repeated copies the module helper _until_read. Copy: `test_provider_vercel.py:3534`.
- `test_provider_vercel.py:3789-3799` DL 10 L. Nested sink that rejects every chunk with ValueError('bad frame'). Copy: `test_provider_vercel.py:3602`.
- `test_provider_vercel.py:4568-4586` DL 12 L. Nested gated copier in the one-waiter-cancel test, with its release and started events. Copy: `test_provider_vercel.py:4439`.
- `test_snapshots.py:855-885` DL 16 L. _orphaned_env repeats the FailingBindUsage factory and the fake snapshot call. Copy: `test_snapshots.py:690`.
- `test_trees.py:274-283` RT 10 L. test_a_git_path_part_in_any_letter_case_is_a_bad_archive repeats three .git archives of test_a_refused_archive_stores_no_blob. Copy: `test_trees.py:226`.
- Small: `test_box_lease.py` 1174-1192 DL 8; `test_environment.py` 245-247 TF 3, 600-603 TF 4; `test_grants.py` 263-270 RT 8; `test_local_egress_proxy.py` 119-126 RT 8, 129-136 RT 8; `test_metering.py` 200-208 RT 8; `test_provider_apple_container.py` 384-388 TF 5, 521-522 TF 2, 684-692 DL 8, 1132-1142 DL 9; `test_provider_blaxel.py` 433-439 RT 7; `test_provider_docker.py` 559-567 RT 9; `test_provider_e2b.py` 218-226 NW 9, 1089-1096 RT 8; `test_provider_gke.py` 1082-1093 DL 9; `test_provider_hf_sandbox.py` 607-612 RT 4, 776-784 RT 9, 855-863 RT 7; `test_provider_kata.py` 427-432 RT 4, 435-440 TF 6; `test_provider_kernel.py` 595-601 RT 7, 1712-1719 DL 7; `test_provider_langsmith.py` 1127-1133 DL 6; `test_provider_modal.py` 1706-1715 DL 9; `test_provider_openshift.py` 215-222 TF 8, 354-367 DL 1; `test_provider_prime.py` 491-498 RT 8; `test_provider_runloop.py` 553-560 RT 8, 731-738 RT 7, 774-774 TF 1, 903-911 RT 8, 1216-1224 RT 9, 1300-1307 RT 8; `test_provider_sail.py` 711-720 RT 9, 2025-2043 DL 2; `test_provider_sbx.py` 539-546 RT 8; `test_provider_vercel.py` 1229-1237 RT 9, 1294-1301 RT 8, 3034-3036 TF 3; `test_retry.py` 290-294 RT 5, 313-315 TF 3; `test_services.py` 295-314 RT 5, 718-726 RT 9; `test_snapshots.py` 498-515 RT 4, 1368-1377 DL 5; `test_transfer.py` 239-248 RT 9 M; `test_trees.py` 122-130 RT 9, 440-446 RT 7

### `backend/core/service_gateway` (125 lines)

- `dashboard.py:1059-1115` DL 22 L. _search_semantic repeats paging, by_id lookup, summary truncation and result dict assembly from the lexical search. Copy: `dashboard.py:1308`.
- `dashboard.py:1363-1542` DL 85 M. _search_bm25 copies _search_lexical: scope, all filters, selected columns, paging, page query and result rows. Copy: `dashboard.py:1160`.
- Small: `__init__.py` 3-7 DC 5; `language_models.py` 270-287 DC 2; `react_compat.py` 82-84 DL 2; `safe_exec.py` 111-121 DC 7, 216-221 DC 2

### `backend/core/service_gateway/agents` (466 lines)

- `computer_tools.py:332-402` DL 16 L. call_computer and computer_tools copy call_browser and browser_tools: read control, POST /tool, map HTTP errors, then the same make/run closure over _SPECS. Copy: `browser_tools.py:400`.
- `folder_workspace.py:133-149` DL 10 M. _write_new walks path parts with O_NOFOLLOW and mkdir by hand. _make_folder repeats the same walk. Copy: `folder_workspace.py:258`.
- `generalist.py:623-732` DC 53 L. register_blocking and wait_for_blocking_decision, plus the _blocking_pending map and its branches in resolve() (679-684) and cancel() (698-700).
- `generalist.py:1640-2036` DL 65 L. The same tool_end emit dict is written out 12 times in _ApprovalGatedTool, with only status and result different. Copy: `generalist.py:1798`.
- `generalist.py:7001-7436` DL 45 L. Eight _wrap_tool_with_approval calls repeat the same trust_mode, registry, emit, outer_loop, wizard_state, authoring_flag and approval_owner arguments. Copy: `generalist.py:6701`.
- `generalist.py:7764-7777` DL 10 L. _is_spent_quota repeats the exception-chain walk (seen set, stack, groups, cause and context) of _is_capacity_error. Copy: `generalist.py:7732`.
- `mcp_connector_tools.py:340-372` NL 31 M. _hosted_kind and _hosted_preset infer a connection's kind and preset from its name and server URL, because the hosted list 'does not send it'.
- `pi_react.py:236-251` DL 16 L. _with_user_text appends a user message and joins it into a last user message. _join_user_runs already does exactly this join for text and block content. Copy: `pi_react.py:254`.
- `pi_react.py:314-323` NW 10 L. _chunk_json only returns chunk.model_dump_json(exclude_none=True).
- `scratch_tools.py:32-46` OA 14 L. ScratchStore Protocol declares files, read and write for one real implementation, core.storage.scratch_files.ScratchFiles, which its own docstring names.
- `steering.py:63-448` NL 115 H. SteerStore keeps a full second in-process implementation (five dicts, a lock, two purge helpers, and an engine-is-None branch in each of open_turn, post, take, mark_delivered, return_unread, withdraw).
- Small: `attachment_sandbox.py` 3065-3071 DC 4; `chat_box_image.py` 335-351 DC 1; `chat_environment_setup.py` 82-86 OA 5; `chat_repo.py` 148-149 DC 2; `chat_repo_publish.py` 1107-1108 IC 2; `cli_turn.py` 2291-2295 DL 3; `command_groups.py` 142-147 DL 4; `computer_tools.py` 230-236 DL 6; `generalist.py` 2023-2024 IC 2, 2838-2844 DC 1, 5773-5778 DL 5, 6824-6828 DL 4, 7741-7742 IC 2; `github_mcp.py` 200-201 IC 2; `host_shell.py` 315-323 DL 4; `local_command_runner.py` 1112-1118 OA 7; `mcp_connector_tools.py` 468-479 NW 8; `pi_bridge.py` 232-248 OA 8; `pi_react.py` 666-679 DL 7; `secret_manage.py` 105-106 DL 1; `subagents.py` 665-677 DL 2; `workspace_tools.py` 882-883 DL 1

### `backend/core/service_gateway/artifacts` (37 lines)

- `tests/test_runtime.py:639-654` RT 16 L. test_a_built_bundle_reads_its_output_once proves the same bundle cache hit as the later second-file-request test. Copy: `tests/test_runtime.py:831`.
- `tests/test_runtime.py:738-762` RT 21 L. The over-the-cap concurrency test copies the 8-thread barrier test; only the patched cache cap differs. Copy: `tests/test_runtime.py:857`.

### `backend/core/service_gateway/datasets` (11 lines)

- Small: `planner.py` 150-154 DL 4; `profiler.py` 101-106 IC 5, 309-310 IC 2

### `backend/core/service_gateway/embedding_pipeline` (80 lines)

- `core.py:295-304` NL 10 M. The non-blackbox branch calls summarize_task for DSPy dataset payloads.
- `core.py:528-554` DC 27 L. backfill_missing_embeddings has no production caller. Only the package __init__ re-export and its own tests name it.
- `summarizer.py:228-282` DL 35 L. summarize_blackbox_task repeats summarize_task line for line: same fallback, LM build, usage sink, truncation limits and except path. Copy: `summarizer.py:172`.
- Small: `conversations.py` 240-244 IC 5; `core.py` 339-341 DC 3

### `backend/core/service_gateway/optimization` (5,947 lines)

- `blackbox/classification.py:66-84` DC 19 L. json_schema builds a structured-output schema that no production importer of this module uses.
- `blackbox/exec_shim.py:259-268` NW 10 L. _tail only calls data.decode with errors='replace'; it cuts no tail.
- `blackbox/gepa_engine.py:602-620` OA 11 L. _unless_unseen is a generic callable wrapper with a TypeVar, but it has one caller, with list_files and an empty path.
- `blackbox/harness.py:40-78` NL 28 L. Block of `X as X` re-exports that keeps old names alive after the split into harnesses/ modules, including many private Pi, Prime, Codex and OpenCode names.
- `blackbox/harness_bridge.py:1395-1416` DC 22 L. guard_policy is a test-only wrapper that forwards to _hashed_policy(hidden_hashes(...)). Its fold_case=True option is also used only by tests.
- `blackbox/harness_bridge.py:2690-2706` DC 17 M. install_shim, which writes the `claude` executable, is called only from tests.
- `blackbox/harness_bridge.py:2709-2738` DC 30 M. install_exec_shim has one caller: the exec_commands branch of run_session (2428-2432). No production launch sets exec_commands.
- `blackbox/harness_capture.py:1-906` DC 906 M. The whole module (HarnessCapture, snapshot_session, restore_session and helpers) has no production caller.
- `blackbox/harnesses/antigravity_sdk.py:166-194` DL 27 L. _gateway_url copies the gateway URL validator, with its own _URL_FORBIDDEN constant. Copy: `blackbox/harnesses/terminus.py:270`.
- `blackbox/harnesses/code_puppy.py:196-209` DL 14 L. _check_effort is a copy of the effort membership check that every harness repeats, and one launch runs it twice (_puppy_cfg and _extra_models). Copy: `blackbox/harnesses/opencode_v2.py:132`.
- `blackbox/harnesses/deerflow.py:266-295` DL 26 L. _gateway_url copies the gateway URL validator, with its own _URL_FORBIDDEN constant. Copy: `blackbox/harnesses/terminus.py:270`.
- `blackbox/harnesses/eve.py:437-456` DL 19 L. _reasoning_level only validates the effort against EVE_REASONING_LEVELS and returns it unchanged. Copy: `blackbox/service.py:534`.
- `blackbox/harnesses/fabric.py:131-157` DL 20 M. sweep() in the generated fabric runner repeats the stale temp-root sweep of the shared harness base. Copy: `blackbox/harnesses/base.py:61`.
- `blackbox/harnesses/fabric.py:131-167` DL 17 M. The Fabric run script has its own sweep() plus owner.tmp/owner.lock flock and rename, line for line the logic of base._TEMP_ROOT_SWEEP and _TEMP_ROOT_LOCK. Copy: `blackbox/harnesses/base.py:61`.
- `blackbox/harnesses/grok_build.py:162-184` DL 20 L. Another _gateway_url with the same scheme, host, fragment and credential checks, and the same _URL_FORBIDDEN constant. Copy: `blackbox/harnesses/deerflow.py:266`.
- `blackbox/harnesses/opencode_v2.py:148-176` DL 12 M. _opencode_v2_install copies the download, sha256 check, unpack, install and cleanup shell, and its long comment. Copy: `blackbox/harnesses/goose.py:79`.
- `blackbox/harnesses/opencode_v2.py:157-176` DL 12 L. Release tarball installer (arch case, mktemp, curl, sha256sum, tar, install, cleanup, status) is the goose installer with other names, including the same four-line comment. Copy: `blackbox/harnesses/goose.py:88`.
- `blackbox/harnesses/openhands_sdk.py:137-147` DL 10 L. The runner's DIRECT_ROUTES tuple retypes the names of _NO_DIRECT_KEYS, except LLM_API_KEY and LLM_BASE_URL, which the runner sets again right after. Copy: `blackbox/harnesses/openhands_sdk.py:70`.
- `blackbox/harnesses/openhands_sdk.py:259-287` DL 27 L. _gateway_url copies the gateway URL validator, with its own _URL_FORBIDDEN constant. Copy: `blackbox/harnesses/terminus.py:270`.
- `blackbox/harnesses/openhands_sdk.py:321-332` DL 10 L. _openhands_sdk_install builds the same install-uv-then-warm command, with the same _UV_PIN and _UV_PATH constants. Copy: `blackbox/harnesses/antigravity_sdk.py:227`.
- `blackbox/loop_tools.py:231-262` DC 32 M. _refuse_tool_loop_settings and the file_proposer=False branch (lines 278-281) of refuse_unsupported_proposer.
- `blackbox/native_engines.py:119-149` DC 31 L. adapt(), the upstream text-substitution helper, has no production caller; only its own test uses it.
- `blackbox/native_engines.py:181-235` DL 21 L. A second fill_unscored with its own run_failed and RUN_FAILED_STATUS, for negative infinity instead of None. Copy: `blackbox/protocol.py:76`.
- `blackbox/native_engines.py:198-235` DL 34 M. fill_unscored repeats protocol.fill_unscored with -inf in place of None. Its infos argument is never set in production. Copy: `blackbox/protocol.py:76`.
- `blackbox/native_engines.py:283-318` IC 26 L. ProposerFailedError, raise_if_failed and the outcome fields is_error, killed, returncode and stderr_tail.
- `blackbox/native_engines.py:378-389` DC 12 L. unwrap_text_candidate(), and its TEXT_CANDIDATE_KEY constant at line 180.
- `blackbox/native_engines.py:526-541` DC 16 L. gepa_named_scores() shapes side info for GEPA.
- `blackbox/native_engines.py:739-753` DC 15 L. AutoResearchEngine.process_result writes the candidate, metadata and notebook to an output directory.
- `blackbox/native_engines.py:898-920` DC 23 L. The combine directive branch and the _partner frontier search.
- `blackbox/native_engines.py:959-1023` DC 62 L. Base AutoResearchEngine._brief writes the eval.sh lab brief, including probes and frontier files.
- `blackbox/native_engines.py:1079-1120` DC 39 L. Base AutoResearchEngine._directive_text spells out survey, exploit, combine, pivot and explore directives.
- `blackbox/native_engines.py:1159-1172` DC 14 L. Base AutoResearchEngine._round_prompt.
- `blackbox/native_runtime.py:74-85` DC 12 M. NativeOptions.usage_by_model, usage_lock and the history property.
- `blackbox/protocol.py:1075-1093` DC 19 L. EvalServer.charge() counts evaluations scored outside the scorer.
- `blackbox/repo_scorer.py:2348-2369` DL 10 L. _for_proposer() is a module function with one caller, the public method RepoScorer.for_proposer, which only forwards to it. Copy: `blackbox/repo_scorer.py:1203`.
- `blackbox/repo_services.py:22-64` OA 28 L. RolePlan, record() and plan_role() exist only so plan_roles() can build a small dict.
- `blackbox/repo_services.py:88-105` DC 18 L. repo_services.host_allowed() has no production caller.
- `blackbox/repo_workspace.py:627-643` NW 17 L. _release_failed only calls BoxSession(source, session).release_failed(what), and only a test calls it.
- `blackbox/runner.py:1198-1225` OA 13 L. _takes_positional(fn, count) is a generic helper with one caller, accepts_case, which always passes 2.
- `blackbox/sandbox.py:59-153` NL 75 M. About 30 self-aliased re-exports of sandbox_runtime names, three lines each, many private (_private_root_lock, _RELAY_ENDPOINT_ENVS, _LOCAL_KILLED_EXIT_CODE).
- `blackbox/sandbox.py:296-324` DC 29 M. sandbox_runtime_from_settings is used only by tests.
- `blackbox/sandbox.py:325-343` NL 19 M. _ForwardingModule swaps the module's class so attribute writes here are copied to sandbox_runtime.
- `blackbox/sandbox_contract.py:180-197` DC 18 L. unique_sandbox_name has no production caller; only its own tests and a re-export in sandbox.py use it.
- `blackbox/scorer.py:25-44` OA 20 L. JobScorer protocol with a usage ledger and close() for one implementation, RemoteScorer.
- `blackbox/scorer.py:161-176` DC 16 M. RemoteScorer's direct httpx path with bearer secret, status and JSON error handling.
- `blackbox/service.py:234-289` OA 45 M. JobSpec and job_spec_from_payload copy BlackboxRunRequest field by field so that a second 'unified (wizard v2)' request can share the plumbing.
- `blackbox/service.py:317-348` NL 22 M. LOOP_ROUTES, loop_route and has_loop_route form a migration routing table built from BLACKBOX_REPO_ENGINES itself.
- `blackbox/service.py:401-416` DC 16 L. _shinka_embedding builds an embeddings route stored in NativeOptions.shinka_embedding.
- `blackbox/service.py:668-688` DC 12 L. _final_run probes the scorer for score_observed and carries an observation tuple through FinalRun.observations and _case_results.
- `blackbox/shinka_bundle.py:56-99` DC 43 L. _OPEN_FORMAT, _DIFF_FORMAT and _FULL_FORMAT answer-format prompts.
- `blackbox/shinka_bundle.py:168-254` DC 85 L. parse_response, _clean_path, apply_file_edit and _loose_find parse FILE/OPEN/SEARCH-REPLACE model answers.
- `blackbox/shinka_bundle.py:309-324` DC 16 M. choose_patch_type picks diff, full or cross for a bundle mutation.
- `blackbox/shinka_bundle.py:595-731` DC 101 M. RepoBundle.apply, open_files and write_patch apply a model's text answer to a bundle (changes_text and materialize between them stay).
- `blackbox/shinka_bundle.py:861-871` NW 11 L. _run_git only forwards to repo_tree._git with swapped arguments, and RepoBundle._git forwards again to _run_git.
- `blackbox/shinka_runner.py:313-336` DC 24 M. EvaluatorMailbox._ask_file polls rpc/&lt;id>.json reply files for the sandbox runtime.
- `blackbox/shinka_runner.py:675-725` NL 20 L. build_config keeps non-stepped branches: key_env routes, embedding model, novelty key, and the diff/full/cross patch mix with _UPSTREAM_PATCH_TYPE_PROBS.
- `blackbox/shinka_runner.py:780-948` DC 167 L. usage_kind, usage_header and UsageLedger (client tagging, sync/async/embedding wrappers, counters) exist only for the retired sandbox transport.
- `blackbox/shinka_runner.py:1277-1346` DC 50 M. install_repo_mode's sample and apply_bundle_patch replacements serve upstream's own patch steps.
- `blackbox/shinka_runner.py:1540-1566` DC 27 L. record_tool_calls and tool_calls_for, with their lock and dict, plus the LineageReporter editor parameter.
- `blackbox/shinka_runner.py:2364-2386` DC 23 L. _archive_artifacts packs the run folder into native_artifacts.tar.gz.b64 only when not stepped.
- `blackbox/tests/mocks.py:105-205` DC 90 L. FakeSandboxSession (script, produces, commands) and most of FakeSandboxRuntime are never exercised.
- `blackbox/tests/mocks.py:215-280` OA 13 L. FakeGateway has cost and delay_seconds options, with their fields and branches in answer().
- `blackbox/tests/test_auto.py:404-418` DL 14 L. CrashingEngine is defined a second time with the same run() that raises RuntimeError("engine crashed"). Copy: `blackbox/tests/test_auto.py:367`.
- `blackbox/tests/test_best_of_n.py:621-689` DL 62 L. The engine, step_log, trees and owner fixtures are copied line for line from the engine-loop tests. Copy: `backend/core/worker/tests/test_engine_loop.py:81`.
- `blackbox/tests/test_engines.py:627-642` DL 16 L. The nested crash() scorer raises for the text "broken" and otherwise returns the vowel score. Copy: `blackbox/tests/test_engines.py:250`.
- `blackbox/tests/test_engines.py:1113-1131` DL 17 L. The dollar_capped scorer and its calls counter are copied word for word from the previous test. Copy: `blackbox/tests/test_engines.py:1081`.
- `blackbox/tests/test_gepa_engine.py:107-148` OA 28 L. _InFlightScorer: condition variable, overlap limit, wait timeout and an unread calls counter, used by one test.
- `blackbox/tests/test_gepa_engine.py:489-508` DL 15 L. _repo_run repeats the start_run and EngineLoop construction of _plain_loop; only the generation and the counter differ. Copy: `blackbox/tests/test_gepa_engine.py:1434`.
- `blackbox/tests/test_gepa_engine.py:596-646` RT 49 M. Real-loop test that a step removing notes.txt gives no version. Copy: `blackbox/tests/test_gepa_engine.py:659`.
- `blackbox/tests/test_gepa_engine.py:1309-1328` DL 17 L. Inline start_run plus EngineLoop construction, identical to _plain_loop except for the exposed box counter. Copy: `blackbox/tests/test_gepa_engine.py:1434`.
- `blackbox/tests/test_harness_bridge.py:284-310` DL 15 L. Detached-tool script, pid-file read, wait-until-dead loop and cleanup kill, copied from the timeout test. Copy: `blackbox/tests/test_harness_bridge.py:248`.
- `blackbox/tests/test_harness_bridge.py:698-709` RT 12 L. Repeats the previous tool-call test with an extra max_tool_calls key that the bridge no longer reads. Copy: `blackbox/tests/test_harness_bridge.py:682`.
- `blackbox/tests/test_harness_bridge.py:2494-3867` DL 26 L. Nine tests repeat the inline git init/add/commit loop with user.name/user.email flags (near 2494, 2540, 2724, 3086, 3257, 3290, 3572, 3693, 3838, 3864). Copy: `blackbox/tests/test_harness_bridge.py:2750`.
- `blackbox/tests/test_harness_bridge.py:2510-3306` DL 24 L. Four copies of the seven-line subprocess.run git status --porcelain --untracked-files=all block (2510, 2737, 2973, 3300). Copy: `blackbox/tests/test_harness_bridge.py:3881`.
- `blackbox/tests/test_harness_bridge.py:2768-2783` RT 16 L. test_a_setup_that_edits_a_tracked_file_stops_with_its_command_and_the_file runs the same command and parent edit as the later parametrized undo test. Copy: `blackbox/tests/test_harness_bridge.py:3661`.
- `blackbox/tests/test_harness_bridge.py:3604-3620` RT 17 L. test_a_setup_that_makes_a_commit_stops_with_its_command checks only the moved HEAD error and no done.json. Copy: `blackbox/tests/test_harness_bridge.py:3623`.
- `blackbox/tests/test_harness_bridge.py:3633-3642` DL 10 L. Nested git() helper inside one test runs a git command in the checkout and returns stdout. Copy: `blackbox/tests/test_harness_bridge.py:3881`.
- `blackbox/tests/test_harness_bridge.py:3855-3878` RT 16 L. Restore through a parent folder linked inside the checkout repeats the outside-link test line by line. Copy: `blackbox/tests/test_harness_bridge.py:3829`.
- `blackbox/tests/test_harness_capture.py:215-1429` DL 41 L. About 30 tests repeat the same three setup lines: name workspace and session_dir under tmp_path, then mkdir each one.
- `blackbox/tests/test_harness_capture.py:230-426` DL 16 L. Two tests build HarnessCapture by hand with all the fixed arguments only to pass their own snapshot function. Copy: `blackbox/tests/test_harness_capture.py:230`.
- `blackbox/tests/test_harness_capture.py:344-361` RT 18 L. test_a_listed_command_inside_a_model_tool_call_commits_once logs one make record and answers one make tool call. Copy: `blackbox/tests/test_harness_capture.py:364`.
- `blackbox/tests/test_harness_capture.py:662-718` DL 14 L. flaky_commit is defined twice: record a value, fail on the second call, else call the real commit. Copy: `blackbox/tests/test_harness_capture.py:662`.
- `blackbox/tests/test_harness_deerflow.py:16-42` RT 27 L. Hand-written synthetic Pi JSON is parsed by the shared parse_pi_output. Copy: `blackbox/tests/test_harness_eve.py:155`.
- `blackbox/tests/test_harness_fabric.py:19-33` DC 15 L. _FAKE_UV shell stub is defined but never used.
- `blackbox/tests/test_harness_kimi_code.py:178-207` DL 20 L. The fake-binary, tree and lab setup and the subprocess environment are copied from the Grok Build entry test. Copy: `blackbox/tests/test_harness_grok_build.py:81`.
- `blackbox/tests/test_harness_mini_swe_agent.py:27-47` DC 21 L. Optional minisweagent imports with ImportError fallback, plus the _FAKE_UV script, are never used.
- `blackbox/tests/test_harness_openhands_sdk.py:395-410` DL 12 L. The list of eleven bad gateway URLs repeats the Antigravity SDK harness test. Copy: `blackbox/tests/test_harness_antigravity_sdk.py:310`.
- `blackbox/tests/test_harness_prime.py:104-114` RT 11 L. Checks the same --model suffix for every effort again, through harness_entry. Copy: `blackbox/tests/test_harness_prime.py:30`.
- `blackbox/tests/test_harness_qwen_code.py:45-79` DC 35 L. Helpers _merge and _fill_env re-implement Qwen Code's settings merge and env fill, but no test calls them.
- `blackbox/tests/test_harness_qwen_code.py:94-124` DL 18 L. Third copy of the fake-binary, tree and lab setup with the same subprocess environment. Copy: `blackbox/tests/test_harness_grok_build.py:81`.
- `blackbox/tests/test_harness_terminus.py:534-575` DL 22 M. Fake uv script and the UV_OFFLINE warm-cache install test nearly match the OpenHands SDK versions. Copy: `blackbox/tests/test_harness_openhands_sdk.py:525`.
- `blackbox/tests/test_loop_tools.py:445-466` DL 20 L. Nested fake `differ` is an exact copy of the one in the earlier seed-change test. Copy: `blackbox/tests/test_loop_tools.py:255`.
- `blackbox/tests/test_loop_tools.py:817-839` RT 15 L. The Best-of-N harness choice test repeats the GEPA test: runs_harness_step, unsupported_proposer_settings and dropped_loop_settings for another engine id. Copy: `blackbox/tests/test_loop_tools.py:668`.
- `blackbox/tests/test_loop_tools.py:1224-1252` RT 27 M. The two-keys-and-same-keys-on-resume test repeats the refused-tree test, with a failed CommandResult in place of TreeRejectedError. Copy: `blackbox/tests/test_loop_tools.py:1186`.
- `blackbox/tests/test_loop_tools.py:1508-1881` DL 85 L. Seven tests paste the same SimpleNamespace options and EngineContext over _DirBox, about 18 lines each. Only run_command, proposer_setup and list_files differ. Copy: `blackbox/tests/test_loop_tools.py:1609`.
- `blackbox/tests/test_native_engines.py:31-40` RT 10 L. Test of adapt(), a helper that no production code calls.
- `blackbox/tests/test_package_setup.py:29-43` DL 12 L. The first test builds a wheel, digest and index artifact inline; the _wheel helper below builds the same. Copy: `blackbox/tests/test_package_setup.py:79`.
- `blackbox/tests/test_protocol.py:504-527` RT 18 L. The failed-run-after-metric-error test copies the failed-run-after-clean-case test; only the first case's answer differs. Copy: `blackbox/tests/test_protocol.py:477`.
- `blackbox/tests/test_protocol.py:819-835` RT 17 L. The flat-tool round-trip test repeats the exact-output tests of openai_tools and tool_calls_from_openai. Copy: `blackbox/tests/test_protocol.py:569`.
- `blackbox/tests/test_repo_compose.py:39-55` DL 15 L. _archive repeats the tar-packing helper of test_repo_constraints.py, which also supports links. Copy: `blackbox/tests/test_repo_constraints.py:51`.
- `blackbox/tests/test_repo_constraints.py:107-135` NL 29 L. Two tests prove that the retired optimize.toml name is ignored.
- `blackbox/tests/test_repo_constraints.py:971-980` RT 10 L. test_an_empty_mcp_file_in_the_snapshot_passes asserts empty MCP files, which test_run_and_metric_accept_the_role_keys already covers. Copy: `blackbox/tests/test_repo_constraints.py:937`.
- `blackbox/tests/test_repo_constraints.py:1054-1065` RT 12 L. The proposer-gets-no-metric-servers test reads the same fixture whose exact run and metric server lists the previous test asserts. Copy: `blackbox/tests/test_repo_constraints.py:1028`.
- `blackbox/tests/test_repo_constraints.py:1262-1280` RT 14 L. The hostile MCP file test has the same body and signature as test_a_bad_mcp_file_fails_with_a_reason. Copy: `blackbox/tests/test_repo_constraints.py:1135`.
- `blackbox/tests/test_repo_constraints.py:1690-1720` RT 26 L. Two [sandbox] compose tests repeat test_repo_compose.py: services filled from the snapshot, and a file without services refused. Copy: `blackbox/tests/test_repo_compose.py:98`.
- `blackbox/tests/test_repo_scorer.py:300-331` RT 22 L. The run-without-root test copies the recorder and flow of the test above and changes only root_has_capabilities and the expected flag. Copy: `blackbox/tests/test_repo_scorer.py:271`.
- `blackbox/tests/test_repo_scorer.py:1273-1282` RT 10 L. test_one_stage_is_enough scores the same one-stage 'double' script as the test directly above it. Copy: `blackbox/tests/test_repo_scorer.py:1260`.
- `blackbox/tests/test_repo_scorer.py:1448-1600` DL 33 L. The same metric source that calls stage 'failing' and returns str(StageError) is pasted in five tests. Copy: `blackbox/tests/test_repo_scorer.py:1295`.
- `blackbox/tests/test_repo_scorer.py:1643-1679` DL 24 L. Two nested stop() stubs raise _traffic_stop() and BudgetReached('spent'), as the module-level _stop_at_the_traffic and _stop_the_stage do. Copy: `blackbox/tests/test_repo_scorer.py:2872`.
- `blackbox/tests/test_repo_scorer.py:1898-1912` RT 15 L. test_stage_answers_keep_a_clean_version_scored_when_writes_touch_every_file is a strict subset of the next metric-stage-answer test. Copy: `blackbox/tests/test_repo_scorer.py:1942`.
- `blackbox/tests/test_repo_scorer.py:1982-2059` DL 54 L. _LayoutFailingRuntime and the nested _BusyRuntime each re-implement a runtime whose write_files raises one error. Copy: `blackbox/tests/test_repo_scorer.py:2076`.
- `blackbox/tests/test_repo_scorer.py:2211-2228` RT 18 L. The default-flag test repeats the same status/where matrix, the same 422, the same text and the same closed-box check through dispatch. Copy: `blackbox/tests/test_repo_scorer.py:2186`.
- `blackbox/tests/test_repo_scorer.py:3639-3680` DL 15 L. _mcp_relay builds the same _StageRelay as _service_relay, with the same secret, hosts, env and recorder wiring. Copy: `blackbox/tests/test_repo_scorer.py:2983`.
- `blackbox/tests/test_repo_scorer.py:4575-4623` RT 46 M. The two-parallel-calls MCP stage test repeats the three-parallel-calls test: overlap, distinct urls, redaction, 302 and call records. Copy: `blackbox/tests/test_repo_scorer.py:4526`.
- `blackbox/tests/test_repo_scorer.py:5383-5397` DL 10 L. The function-entry traceback test builds the whole RepoScorer and RepoWorkspace again with the _shell_run_scorer settings. Copy: `blackbox/tests/test_repo_scorer.py:5245`.
- `blackbox/tests/test_repo_scorer.py:5505-5517` DL 11 L. Creating a throwaway venv, building PATH, asking for purelib and checking that it is under tmp_path is copied between two tests. Copy: `blackbox/tests/test_repo_scorer.py:5472`.
- `blackbox/tests/test_repo_scorer.py:5601-5618` DL 18 L. _LateForgerySession repeats the __init__ and __getattr__ delegation of _WriteTouchingSession. _SecondFrame and _Cdpath repeat it again. Copy: `blackbox/tests/test_repo_scorer.py:582`.
- `blackbox/tests/test_repo_scorer.py:6181-6197` DL 13 L. The RepoScorer(RepoWorkspace(...)) block with ScorerGateway is copied from the preceding model-key test; similar blocks are at 6067 and 6262. Copy: `blackbox/tests/test_repo_scorer.py:6129`.
- `blackbox/tests/test_repo_services.py:215-227` TF 13 L. test_allowed_calls_work_forbidden_calls_fail_and_no_key_is_exposed asserts _SECRET is absent, but no code ever receives _SECRET.
- `blackbox/tests/test_repo_snapshots.py:138-237` DL 40 M. _StageSnapshotRuntime reimplements _SnapshotRuntime: same constructor state, open-error raise, snapshot copy, key recording and release_snapshot. Copy: `blackbox/tests/test_repo_snapshots.py:47`.
- `blackbox/tests/test_repo_snapshots.py:312-347` DL 24 L. _space and _candidate copy _space and _open from test_repo_workspace.py. Copy: `blackbox/tests/test_repo_workspace.py:186`.
- `blackbox/tests/test_repo_tree.py:38-54` DL 15 L. _tree writes files under source and packs tree.tgz, as _archive in test_repo_workspace.py does. Copy: `blackbox/tests/test_repo_workspace.py:68`.
- `blackbox/tests/test_repo_tree.py:450-459` RT 10 L. test_a_symlink_replaced_by_a_plain_file_is_allowed repeats test_link_edits_allows_a_link_that_git_turns_into_a_file. Copy: `blackbox/tests/test_repo_tree.py:276`.
- `blackbox/tests/test_repo_tree.py:589-600` TF 12 L. test_a_carriage_return_file_line_changes_the_file_that_git_reads runs plain git apply through a test helper.
- `blackbox/tests/test_repo_tree.py:616-625` TF 10 L. test_an_unknown_header_line_changes_the_file_that_git_reads runs plain git apply through a test helper.
- `blackbox/tests/test_repo_tree.py:653-664` TF 12 L. test_a_header_line_that_ends_the_git_header_changes_the_file_that_git_reads runs plain git apply for two header lines.
- `blackbox/tests/test_repo_workspace.py:503-522` DL 19 L. The local failing() patch that raises _BoxCallError on the answer write is copied in _fail_answer_step's "write" branch. Copy: `blackbox/tests/test_repo_workspace.py:631`.
- `blackbox/tests/test_repo_workspace.py:1071-1083` RT 13 L. test_a_root_without_capabilities_fails_closed_and_reads_no_tree_file repeats the fault="refuse" case. Copy: `blackbox/tests/test_repo_workspace.py:1056`.
- `blackbox/tests/test_repo_workspace.py:2383-2447` RT 58 L. A second _SnapshotRuntime fake plus two tests: candidate opens from the snapshot, and a failed snapshot falls back to a tar. Copy: `blackbox/tests/test_repo_snapshots.py:385`.
- `blackbox/tests/test_runner.py:1158-1272` DL 29 L. Four tests repeat the same call folder setup and STAGE_COMMAND_FLAG subprocess.run block. Copy: `blackbox/tests/test_runner.py:1204`.
- `blackbox/tests/test_runner.py:1324-1505` DL 25 L. Three nested Client classes with the same `sent` list and `answers` recorder, differing only in the frame yielded. Copy: `blackbox/tests/test_runner.py:1397`.
- `blackbox/tests/test_runner.py:1561-1581` RT 21 L. test_box_gets_only_the_ascent_helper_names re-checks the env names from start_service_proxy. Copy: `blackbox/tests/test_runner.py:1530`.
- `blackbox/tests/test_runner.py:1584-1594` RT 11 L. Test that the removed `skynet` helper module cannot be imported. Copy: `blackbox/tests/test_runner.py:195`.
- `blackbox/tests/test_runner.py:2041-2073` DL 10 L. Two tests write input.json, run the runner and read output.json by hand. Copy: `blackbox/tests/test_runner.py:1983`.
- `blackbox/tests/test_runner.py:2892-3119` DL 20 L. The /proc scan tests rebuild the same metric box, payload, input file and key file. Copy: `blackbox/tests/test_runner.py:2892`.
- `blackbox/tests/test_runner.py:3307-3322` DL 14 L. Nested `post` helper that POSTs JSON and decodes the status and body. Copy: `blackbox/tests/test_runner.py:3339`.
- `blackbox/tests/test_sandbox.py:359-371` DL 12 L. _kill_deadline_error builds a SandboxInfraError raised from a TimeoutError. Copy: `blackbox/tests/test_sandbox_bridge_errors.py:40`.
- `blackbox/tests/test_sandbox.py:438-480` RT 14 L. Two parametrized tests repeat the error-class mapping matrix through session.run. Copy: `blackbox/tests/test_sandbox_bridge_errors.py:55`.
- `blackbox/tests/test_sandbox_log.py:233-324` DL 36 L. Four nested _Broken/_Refused session classes repeat the full logged_command `run` signature just to raise an error. Copy: `blackbox/tests/test_sandbox_log.py:264`.
- `blackbox/tests/test_sandbox_runtime.py:28-117` NL 50 M. _MOVED_NAMES list, identity test per re-export, and the test that a patch on `sandbox` is forwarded to `sandbox_runtime`.
- `blackbox/tests/test_sandbox_scorer.py:34-45` DC 12 L. Tests ScorerUsage, a ledger class that only tests construct. Production has only the import and type annotation in scorer.py.
- `blackbox/tests/test_scorer.py:122-137` RT 11 L. Two load_scorer_from_code lookup tests copy the runner tests line for line, with the same code strings and asserts. Copy: `blackbox/tests/test_runner.py:177`.
- `blackbox/tests/test_service.py:730-758` RT 10 L. Two full Auto runs differ only in the reflection config and the expected reasoning_effort (high or None). Copy: `blackbox/tests/test_service.py:730`.
- `blackbox/tests/test_service.py:834-846` DL 11 L. ManagedScorer is a copy of the local Scorer class in the previous test: a usage ledger plus vowel_scorer and an empty close. Copy: `blackbox/tests/test_service.py:785`.
- `blackbox/tests/test_service.py:2619-2651` DL 18 L. The capture() stub for NativeOptions and the repo JobSpec plus run_job call are written twice in adjacent tests. Copy: `blackbox/tests/test_service.py:2567`.
- `blackbox/tests/test_service.py:3024-3034` RT 11 L. The 'search that stops on its score' test calls _outcome_run with a target above the held-out mean, as the previous test does. Copy: `blackbox/tests/test_service.py:3011`.
- `blackbox/tests/test_service.py:3360-3374` OA 15 L. Patches a row out of LOOP_ROUTES to reach a state production cannot have. The table is derived from all engines with one target kind.
- `blackbox/tests/test_shinka_evolve.py:524-558` RT 23 L. The refused-proposer-setting test has the same context, run call and final asserts as the refused-MCP test. Only the route, repo, proposer and message differ. Copy: `blackbox/tests/test_shinka_evolve.py:491`.
- `blackbox/tests/test_shinka_evolve.py:626-636` DL 11 L. An inline check_budget closure counts to seven and raises BudgetReached, exactly as _seven_checks_then does right after this test. Copy: `blackbox/tests/test_shinka_evolve.py:656`.
- `blackbox/tests/test_shinka_evolve.py:1729-1758` RT 15 L. Two tests run the identical fake-Popen _drive call and each checks a few fixed environment variables. Copy: `blackbox/tests/test_shinka_evolve.py:1422`.
- `blackbox/tests/test_shinka_evolve.py:2145-2319` RT 45 L. Drain tests for an overlong line, an unreadable line and a non-UTF-8 line share one body: same child script, stop handler, server, and ("late", 3.0) asserts. Copy: `blackbox/tests/test_shinka_evolve.py:1316`.
- `blackbox/tests/test_shinka_runner.py:575-594` DL 18 L. test_a_case_with_no_score_fails_the_program builds the two-case rpc files, scorer and gen_2 program by hand. Copy: `blackbox/tests/test_shinka_runner.py:605`.
- `blackbox/tests/test_shinka_runner.py:768-807` RT 16 L. Two tests that a run with no scored version keeps the seed have identical asserts and differ only in the parent responses. Copy: `blackbox/tests/test_shinka_runner.py:788`.
- `blackbox/tests/test_shinka_runner.py:1444-1480` RT 37 L. test_the_gate_holds_a_proposal_while_a_database_retry_is_queued repeats the "retries" case of the parametrized gate test. Copy: `blackbox/tests/test_shinka_runner.py:1395`.
- `blackbox/tests/test_shinka_runner.py:2047-2638` DL 40 L. Four execute() tests repeat the upstream-stub block. RecordingScorer is defined twice, and the recording runner factory is written three times. Copy: `blackbox/tests/test_shinka_runner.py:2105`.
- `blackbox/tests/test_tree_sandbox_lease.py:148-272` DL 95 L. The autouse lease teardown and the fake box, clock and provider repeat test_box_lease. Copy: `backend/core/sandbox/tests/test_box_lease.py:36`.
- `blackbox/tests/test_tree_sandbox_lease.py:286-463` DL 55 L. The engine, step_log and trees fixtures and the _tree helper are copies of those in test_tree_sandbox.py. Copy: `blackbox/tests/test_tree_sandbox.py:51`.
- `blackbox/tests/test_tree_sandbox_lease.py:921-937` DL 14 L. The nested scan() helper repeats the subprocess.run call that runs SCAN_SCRIPT. Copy: `blackbox/tests/test_tree_sandbox_lease.py:128`.
- `blackbox/workspace_scorer.py:39-309` OA 190 M. _SlotBox implements a fake SandboxEnvironment so SandboxPool can count threads for run_on_pool.
- `data.py:241-251` IC 11 L. _is_signature_field tries isinstance against dspy.InputField/OutputField, swallows TypeError, then checks a __dspy_field_type attribute.
- `tool_overlay.py:24-161` DC 138 L. BundleIncompatibleError, ToolSchemaDriftError, fresh_program_for_bundle and the description/name override helpers.
- `tool_overlay.py:194-264` DC 68 L. snapshot_tool_schema_hashes, _assert_tool_set_matches with its never-set strict option, and the export list.
- `training_ground/__init__.py:11-34` DC 24 L. Package re-exports of the registry and bundle symbols.
- `training_ground/registry.py:1-141` DC 141 M. Runtime bundle loader: load_bundle, bundle_path_for, version checks, cache, reset_cache, plus re-exports of tool_overlay symbols.
- `training_ground/types.py:1-64` DC 64 L. Bundle and PairedBootstrapResult models for an on-disk bundle format.
- `trajectory.py:128-139` IC 12 L. capture_proposal_prompts branches for a non-GEPA optimizer name and for a missing gepa proposer.
- `unified/tests/test_metric_model.py:57-68` TF 12 L. Tests that docstrings hold 'Args:' and 'Returns:', and that a removed parameter name is absent from a signature.
- `workflow.py:356-376` DC 21 L. WorkflowIntrospection result class, returned by validate_workflow (also lines 450-454).
- Small: `blackbox/harness_bridge.py` 2690-2708 DC 2 M; `blackbox/harnesses/cline.py` 78-82 DL 5; `blackbox/harnesses/code_puppy.py` 177-193 DL 9; `blackbox/harnesses/codex.py` 89-93 DL 5; `blackbox/harnesses/eve.py` 437-456 DL 1; `blackbox/harnesses/fabric.py` 223-238 DL 8 M, 296-300 DL 5; `blackbox/harnesses/goose.py` 124-126 DL 3; `blackbox/harnesses/grok_build.py` 162-184 DL 3, 201-205 DL 5; `blackbox/harnesses/hermes.py` 253-257 DL 5; `blackbox/harnesses/kimi_code.py` 244-248 DL 5; `blackbox/harnesses/mini_swe_agent.py` 246-250 DL 5; `blackbox/harnesses/openhands.py` 238-242 DL 5; `blackbox/harnesses/openhands_sdk.py` 259-287 DL 2, 359-363 DL 5; `blackbox/harnesses/qwen_code.py` 209-213 DL 5; `blackbox/harnesses/swe_agent.py` 210-214 DL 5; `blackbox/native_engines.py` 118-149 DC 1, 378-391 DC 2, 526-543 DC 2; `blackbox/registry.py` 24-71 OA 8; `blackbox/repo_constraints.py` 25-69 NL 9; `blackbox/repo_services.py` 112-145 OA 5; `blackbox/repo_workspace.py` 367-367 DC 1, 1012-1016 DC 5, 1022-1166 DC 8; `blackbox/rule_judge.py` 325-329 DC 5; `blackbox/runner.py` 195-196 DL 1, 1603-1610 DC 8, 2110-2112 NL 3 M; `blackbox/sandbox.py` 196-197 DL 2; `blackbox/sandbox_contract.py` 19-20 DC 2; `blackbox/sandbox_scorer.py` 71-76 DC 6, 178-180 DC 3; `blackbox/shinka_runner.py` 2469-2473 NL 4 M, 2558-2563 NL 6; `blackbox/tests/test_autoresearch.py` 1491-1503 DL 9; `blackbox/tests/test_best_of_n.py` 989-1000 DL 9; `blackbox/tests/test_engines.py` 138-162 DL 9, 445-457 DL 8, 1051-1059 DL 7; `blackbox/tests/test_gepa_engine.py` 95-99 DC 5; `blackbox/tests/test_harness_aider.py` 269-271 RT 3; `blackbox/tests/test_harness_antigravity_sdk.py` 284-286 TF 3, 444-449 RT 6, 471-473 RT 3; `blackbox/tests/test_harness_cline.py` 76-78 RT 3; `blackbox/tests/test_harness_code_puppy.py` 61-63 RT 3; `blackbox/tests/test_harness_codex.py` 285-290 RT 6; `blackbox/tests/test_harness_eve.py` 579-592 DL 9; `blackbox/tests/test_harness_fabric.py` 45-58 DL 9; `blackbox/tests/test_harness_goose.py` 72-74 RT 3; `blackbox/tests/test_harness_grok_build.py` 69-71 RT 3; `blackbox/tests/test_harness_hermes.py` 27-32 DC 6, 85-85 TF 1, 92-101 DL 9; `blackbox/tests/test_harness_kimi_code.py` 166-168 RT 3; `blackbox/tests/test_harness_mini_swe_agent.py` 90-92 RT 3; `blackbox/tests/test_harness_opencode.py` 72-74 RT 3; `blackbox/tests/test_harness_opencode_v2.py` 79-81 RT 3; `blackbox/tests/test_harness_openhands.py` 125-127 RT 3; `blackbox/tests/test_harness_openhands_sdk.py` 540-545 RT 6, 606-608 RT 3; `blackbox/tests/test_harness_qwen_code.py` 82-84 RT 3; `blackbox/tests/test_harness_swe_agent.py` 77-84 DL 5, 407-409 RT 3; `blackbox/tests/test_harness_terminus.py` 506-508 RT 3, 638-640 RT 3; `blackbox/tests/test_native_engines.py` 163-171 RT 4; `blackbox/tests/test_native_runtime.py` 268-275 RT 8; `blackbox/tests/test_protocol.py` 138-143 RT 6; `blackbox/tests/test_repo_gateway.py` 620-632 DL 8; `blackbox/tests/test_repo_scorer.py` 2830-2836 DL 7, 3594-3604 OA 2, 3683-3712 DL 8, 5145-5153 RT 8; `blackbox/tests/test_repo_workspace.py` 475-484 DL 9, 2080-2086 OT 5; `blackbox/tests/test_runner.py` 429-435 RT 7; `blackbox/tests/test_sandbox.py` 57-288 IC 9; `blackbox/tests/test_scorer.py` 133-137 TF 5; `blackbox/tests/test_shinka_evolve.py` 1301-1309 DL 7; `blackbox/tests/test_shinka_runner.py` 526-531 DL 5; `blackbox/tests/test_tree_sandbox.py` 1038-1206 OA 7; `blackbox/tests/test_workspace_scorer.py` 119-119 TF 1; `budget_stop.py` 1-5 NW 5; `data.py` 37-49 IC 7, 44-49 IC 6, 69-74 IC 5, 69-74 IC 1; `llm_error.py` 26-26 NL 1; `training_ground/run_react.py` 303-337 DC 4; `trajectory.py` 575-583 IC 4, 575-583 IC 4; `unified/metric_model.py` 90-91 DC 2, 316-318 IC 2; `unified/tests/test_metric_model.py` 424-428 RT 5; `workflow.py` 247-329 DC 6

### `backend/core/service_gateway/tests` (1,524 lines)

- `test_attachment_sandbox.py:347-356` DL 10 L. _cents prices a box's live time. Copy: `chat_shell_box.py:492`.
- `test_attachment_sandbox.py:1168-1187` RT 17 L. test_a_failed_download_shows_no_detail_from_github fakes a 404 and checks the 'GitHub did not send' note. Copy: `test_attachment_sandbox.py:1451`.
- `test_chat_environment_setup.py:743-759` DL 16 L. slow_count wraps rig.open_box by hand only to set on_stop on each new box. Copy: `test_chat_environment_setup.py:296`.
- `test_chat_repo_publish.py:524-533` RT 10 L. The test sends a stale patch and expects "The change does not apply to the commit it started from." with no new branch. Copy: `test_chat_repo_publish.py:1111`.
- `test_chat_start_steps.py:18-29` DL 12 L. The chat fixture only returns RepoChat(tmp_path, monkeypatch). Copy: `test_chat_repo_publish.py:39`.
- `test_chat_storage_hold.py:145-171` DL 14 L. The postgres fixture creates a uuid schema, an engine with search_path, the tables, and drops the schema again. Copy: `test_chat_network_request.py:277`.
- `test_chat_traffic_reserve.py:67-80` DL 11 L. _start_long makes the box hang, starts the command and parses the session id with the same regex as start_long. Copy: `test_chat_network_runtime.py:48`.
- `test_cli_turn.py:948-958` DL 10 L. The approve closure that records the card and returns (True, "conversation") is identical to the one in the preceding test. Copy: `test_cli_turn.py:901`.
- `test_cli_turn.py:1613-1631` DL 18 L. The nested async_tool helper is copied word for word in _serve_large_list and in the subagent MCP test. Copy: `test_cli_turn.py:1165`.
- `test_cli_turn_accounts.py:421-431` DL 10 L. The fake drive coroutine that records trust_mode and returns "ok" is copied word for word in two Auto-mode tests. Copy: `test_cli_turn_accounts.py:335`.
- `test_cli_turn_features.py:947-964` DL 13 L. _late_prompt repeats the whole body of _model_turn: install the factory, set the provider id, run a turn with the same arguments, return the first prompt. Copy: `test_cli_turn_features.py:1164`.
- `test_cli_turn_features.py:1559-1568` DL 10 L. fail() closure that raises RuntimeError("store down") is written again in the next steer test. Copy: `test_cli_turn_features.py:1493`.
- `test_cli_turn_features.py:2420-2445` DL 18 L. Script that streams text and ends after the interrupt, then the poll, cancel and CancelledError check, repeats the stop test. Copy: `test_cli_turn_features.py:1671`.
- `test_cli_turn_features.py:3428-3442` DL 12 L. prewarm() recorder that appends the config and returns True, plus its list and monkeypatch, is copied. Copy: `test_cli_turn_features.py:3203`.
- `test_code_mode.py:2723-2734` DL 10 L. A write() tool that sets begun, waits on go_on and returns "done" is written three times. Copy: `test_code_mode.py:2542`.
- `test_code_mode.py:2783-2794` DL 10 L. Third copy of the blocking write() tool closure. Copy: `test_code_mode.py:2542`.
- `test_code_mode.py:3744-3753` DL 10 L. broken() tool that always raises ValueError(f"no {path}") is an exact copy. Copy: `test_code_mode.py:534`.
- `test_code_mode.py:4061-4086` DL 13 L. Fake read_scratch_file and edit_scratch_file closures repeat those of the test above, with identical bodies. Copy: `test_code_mode.py:3979`.
- `test_code_mode.py:4177-4187` DL 11 L. route() is an exact copy of the route() closure in the background subagent test. Copy: `test_code_mode.py:3038`.
- `test_code_mode.py:4246-4281` DL 14 L. The full run_react_turn_on_pi call with the same nine boilerplate arguments is repeated in five tests beside _pi_turn. Copy: `test_code_mode.py:3632`.
- `test_computer_tools.py:41-100` DL 15 L. The fake control-channel HTTP server repeats the one in the browser tools test. Copy: `test_browser_tools.py:48`.
- `test_context_usage_event.py:560-570` DL 10 L. The nested slow() price table that blocks on an event is copied from the previous test. Copy: `test_context_usage_event.py:486`.
- `test_context_usage_event.py:589-604` DL 13 L. The fake LiteLLM completion() is written again and differs only in the prompt token count. Copy: `test_context_usage_event.py:193`.
- `test_context_usage_event.py:942-971` DL 21 L. The test defines its own open stdin, recording send, fake process and session setup. Copy: `test_context_usage_event.py:1045`.
- `test_data.py:99-124` RT 16 L. Three tests call extract_signature_fields on the same signature for inputs, outputs and tuple length.
- `test_data.py:153-186` RT 20 L. Six one-line _is_signature_field tests: string, None, int, input field, input as output, output field.
- `test_embedding_pipeline.py:304-337` DC 34 L. Three tests of backfill_missing_embeddings: disabled, nothing missing, and drain thread queued.
- `test_embedding_pipeline.py:372-384` RT 10 L. _fetch_all_success_ids test is a copy of the _fetch_missing_embedding_ids test with the same mocked rows. Copy: `test_embedding_pipeline.py:280`.
- `test_folder_workspace.py:463-476` DL 13 L. test_a_second_close_waits_for_the_kills_of_the_first builds inline the events, held stop function and monkeypatch that _held_kill provides. Copy: `test_folder_workspace.py:491`.
- `test_folder_workspace.py:715-731` DL 13 L. The started/release events and the slow_copy wrapper around copy_folder are defined twice in consecutive tests. Copy: `test_folder_workspace.py:676`.
- `test_generalist_agent.py:1252-1265` RT 14 L. test_only_the_setup_tab_overview_gets_the_launch_tool repeats the setup_tab check on the Overview. Copy: `test_generalist_agent.py:1268`.
- `test_generalist_agent.py:2384-2402` NL 19 L. The test feeds the removed plan_shares and plan_remainders fields to the budget screen and checks that they are ignored.
- `test_generalist_agent.py:2551-2585` DL 12 L. The wrap, create_task, 100-step poll for pending_approval, then decline sequence is written out again here, in the overview launch test and in the auto-review test. Copy: `test_generalist_agent.py:1305`.
- `test_generalist_agent.py:4212-4242` DL 20 L. The nested call() repeats the body of _pending_or_result: wrap the tool, poll for a card, cancel, return the card or result. Copy: `test_generalist_agent.py:4101`.
- `test_generalist_agent.py:4701-4718` RT 18 L. test_submit_runs_through_the_wrapper checks that a full-access submit call reaches the tool with its arguments. Copy: `test_generalist_agent.py:4647`.
- `test_generalist_agent.py:4973-5061` DL 62 L. _ScriptedLM, _Spec, _Listing and _FakeSession are near-verbatim copies of the classes in test_workspace_tools.py. Copy: `test_workspace_tools.py:120`.
- `test_generalist_agent.py:5290-5779` DL 85 L. The in-memory engine, stored chat c1 with one message, and fake _mcp_session block is copied in the browser, scratch, picked-folder and use_folder tests and in _linked_chat. Copy: `test_generalist_agent.py:5717`.
- `test_generalist_agent.py:6801-7094` DL 10 L. The two lines that cut the '* Artifacts:' section out of the prompt and collapse its spaces are repeated in about ten tests. Copy: `test_generalist_agent.py:6801`.
- `test_generalist_agent.py:7366-7787` DL 11 L. The FastAPI app plus FastMCP.from_fastapi projection with the same route_maps and _trim_tool_spec is written five times (7368, 7420, 7476, 7633, 7782). Copy: `test_generalist_agent.py:7366`.
- `test_generalist_agent.py:7382-7395` RT 12 L. Library write and list approval tests copy the bodies of the artifact write and read approval tests. Copy: `test_generalist_agent.py:7121`.
- `test_generalist_repo_checkout.py:473-486` RT 12 L. The quote-turn skills test repeats the full setup of the follow-up skills test: same Skill and same five monkeypatches. Copy: `test_generalist_repo_checkout.py:451`.
- `test_host_shell.py:434-823` DL 40 L. Nearly every scratch-runner test repeats the same block: make home, set HOME and SHELL, build HostCommandRunner(scratch=True), make its workspace, close it in finally. Copy: `test_host_shell.py:474`.
- `test_language_models.py:154-178` RT 16 L. Separate tests that temperature and base_url are forwarded to MeteredLM. Copy: `test_language_models.py:365`.
- `test_language_models.py:625-634` DL 10 L. _FakeLm is a second stand-in with a history list, beside _FakeLM in the same file. Copy: `test_language_models.py:50`.
- `test_mcp_connector_tools.py:147-156` DL 10 L. _ran returns the same result as the default _FakeBroker.call lambda. Copy: `test_mcp_connector_tools.py:93`.
- `test_mcp_connector_tools.py:407-439` DL 18 L. Two tests build events, ApprovalRegistry and _wrap_tool_with_approval by hand; a third copy is at lines 1224-1232. Copy: `test_mcp_connector_tools.py:689`.
- `test_mcp_connector_tools.py:447-497` RT 51 L. Two reconnect-URL tests, for the refusal shape and the _codex_apps meta shape. Copy: `test_mcp_connector_tools.py:575`.
- `test_mcp_connector_tools.py:602-618` DL 15 L. The local_mode branch patches the settings, hosted connection list and desktop token inline. Copy: `test_mcp_connector_tools.py:1052`.
- `test_meta_prompt.py:139-151` TF 13 L. test_meta_prompt_keeps_section_order repeats the prompt's heading list literally.
- `test_pi_bridge.py:329-344` DL 15 L. The test builds its own ASGI receive function, scope and Request, then unwraps body_iterator. Copy: `test_pi_bridge.py:350`.
- `test_pi_bridge.py:857-867` RT 11 L. test_translator_streams_nothing_when_no_artifact_tool_is_called feeds a non-artifact tool with a content argument and expects no patch. Copy: `test_pi_bridge.py:835`.
- `test_pi_react.py:541-561` DL 10 L. Nested `fake_acompletion` that pops the next scripted chunk list and returns an async stream, written twice. Copy: `test_pi_react.py:1276`.
- `test_pi_react_thinking_stream.py:152-206` DL 10 L. Three tests repeat the same first call, three-message pi_history, second call and `replayed` filter; two later tests repeat it again. Copy: `test_pi_react_thinking_stream.py:265`.
- `test_repo_browser.py:142-158` DL 14 L. `_with_editable` builds the same RepoBrowser as `_browser`, with only editable_paths different. Copy: `test_repo_browser.py:40`.
- `test_repo_browser.py:922-932` RT 11 L. test_a_cut_listing_still_pins_the_full_source_id checks the cut flag and the branch id past the entry cap. Copy: `test_repo_browser.py:831`.
- `test_subagent_delivery.py:94-104` DL 10 L. A private _until polling helper is written again. Copy: `test_model_tags.py:418`.
- `test_subagent_runs.py:425-469` RT 45 L. test_a_helper_of_a_chat_in_plan_mode_only_plans repeats two other tests. Copy: `test_subagent_rights.py:157`.
- `test_subagents.py:819-828` RT 10 L. test_subagent_defaults_to_the_parent_model_at_its_default_effort checks that a plain call routes (parent, None). Copy: `test_subagents.py:193`.
- `test_subagents.py:1783-1796` DL 13 L. A nested fake_program that records the program and returns ok is written twice, word for word. Copy: `test_subagents.py:1489`.
- `test_subagents.py:2052-2071` DL 14 L. The local _Funds billing stub repeats the module-level _Billing stub; only the balance differs. Copy: `test_subagents.py:1985`.
- `test_subagents.py:2812-2837` DL 18 L. run_cli and refresh stubs are written inline again, almost word for word. Copy: `test_subagents.py:2719`.
- `test_subagents.py:2881-2917` DL 28 L. Third inline copy of the hold (always fails), refresh and run_cli stubs. Copy: `test_subagents.py:2719`.
- `test_tagged_models.py:206-217` DL 10 L. Nested owed() closure that asks the check and then records a start of "a" is copied from the previous test. Copy: `test_tagged_models.py:170`.
- `test_tagged_models.py:263-274` DL 10 L. Third copy of the same owed() closure, for the CLI test. Copy: `test_tagged_models.py:170`.
- `test_workflow_program.py:408-424` DL 15 L. The input -> mcp lookup -> output spec is written out again, identical to the one in test_mcp_node_calls_tool. Copy: `test_workflow_program.py:199`.
- `test_workflow_program.py:431-457` DL 16 L. The one-node summarize spec is written twice here (good, and bad with one changed port) and once more in the state round-trip test. Copy: `test_workflow_program.py:388`.
- `test_workspace_tools.py:120-161` DL 41 M. _ScriptedLM is a second copy of the scripted dspy.BaseLM that records requests and returns tool calls. Copy: `test_pi_react.py:83`.
- `test_workspace_tools.py:515-531` RT 16 M. A-then-B-then-A branch test repeats the flow of the next test, which starts from a state that also has repo_branch "dev" plus drafts. Copy: `test_workspace_tools.py:534`.
- `test_workspace_tools.py:1007-1022` RT 14 L. The folder-listing read-limit test repeats the file-read limit test: same setup, same filling loop, same error text. Copy: `test_workspace_tools.py:988`.
- `test_workspace_tools.py:1393-1422` RT 20 L. Blank-draft write and blank-draft edit tests copy the repository-file guard test, with identical assertions. Copy: `test_workspace_tools.py:1376`.
- `test_workspace_tools.py:1685-1711` DL 24 L. _Spec and _FakeSession, the fake MCP listing entry and session, are also defined in test_generalist_agent.py. Copy: `test_generalist_agent.py:5022`.
- `test_workspace_tools.py:2720-2786` DL 16 L. Two tests each define the same fake_session context manager with a full docstring. A third copy is at line 1739. Copy: `test_workspace_tools.py:1739`.
- Small: `test_attachment_sandbox.py` 879-888 DL 8; `test_background_commands.py` 809-811 DL 2; `test_chat_box_hold.py` 361-367 DL 7, 420-434 DL 6; `test_chat_box_image.py` 484-492 DL 4; `test_chat_environment_long_steps.py` 388-396 DL 8; `test_chat_network_request.py` 274-274 TF 1; `test_chat_traffic_reserve.py` 676-682 DL 7; `test_chat_workspace_runner.py` 670-673 DL 3; `test_cli_turn.py` 626-636 DL 9; `test_cli_turn_claude_resume.py` 237-238 NL 2, 344-350 DL 3; `test_cli_turn_features.py` 253-260 DL 8, 1127-1142 DL 8, 3110-3115 DL 5; `test_context_usage_event.py` 121-127 RT 7; `test_data.py` 232-238 RT 7; `test_dataset_profiler.py` 219-227 RT 9; `test_embedding_pipeline.py` 204-268 DL 8; `test_generalist_agent.py` 676-689 DL 9, 2757-2765 DL 9, 2784-2796 DL 8, 4966-4970 TF 5, 5290-5295 DL 4, 7339-7344 RT 6; `test_generalist_tool_coverage.py` 55-55 DC 1, 107-111 RT 5; `test_language_models.py` 262-268 RT 7, 395-401 RT 7, 544-552 RT 9; `test_local_egress_proxy.py` 745-759 DL 4; `test_mcp_connector_tools.py` 1341-1343 TF 3; `test_metered_lm.py` 96-101 RT 6; `test_pi_bridge.py` 376-385 OA 8; `test_pi_react.py` 1859-1867 RT 9; `test_pi_react_thinking_stream.py` 101-105 RT 5; `test_repo_browser.py` 372-378 RT 4; `test_safe_exec.py` 140-143 RT 4; `test_steering.py` 99-104 DL 5; `test_steering_review3.py` 205-207 NL 3; `test_subagent_runs.py` 84-92 DL 9; `test_timing.py` 27-35 RT 9; `test_workflow_program.py` 104-108 TF 5; `test_workspace_tools.py` 309-315 NL 7, 366-373 TF 8

### `backend/core/storage` (319 lines)

- `artifacts.py:1174-1199` DL 26 L. ArtifactLibraryStore._owned_entry is a second loader for library entries. Only rename (line 1538) calls it. Copy: `artifacts.py:1220`.
- `artifacts.py:1961-1990` DL 13 L. _lock_user_jobs and _lock_user_library are the same function: a Postgres dialect check plus the same advisory lock SQL. Only the key prefix differs. Copy: `backend/core/api/routers/app_theme.py:92`.
- `base.py:387-397` NL 11 M. JobStore.recover_pending_jobs exists only for the old in-memory queue path. Its docstring says that the claim queue does not need it.
- `code_state.py:345-360` OA 10 L. CodeState._put is a general row writer with key and nullable data parameters. Its one caller, write_output, always passes key="" and bytes.
- `dataset_library.py:121-134` OA 14 L. DatasetBlobStore Protocol has one implementation, PostgresDatasetBlobStore, and every production caller builds that class explicitly.
- `dataset_library.py:223-236` DL 14 L. _column_count repeats the column_order-or-first-row rule of dataset_columns, and returns only the length. Copy: `dataset_library.py:319`.
- `remote.py:1723-1737` DL 14 L. delete_job repeats the full delete_jobs transaction: row delete, pack marking, shard purge, commit and counter eviction. Copy: `remote.py:1821`.
- `remote.py:2699-2775` DL 10 M. The storage-quota override set, delete and list methods copy the run-quota override methods. Copy: `remote.py:2777`.
- `remote.py:4588-4602` DL 15 L. get_queue_metrics has a separate raw-SQL PostgreSQL branch for pending count and oldest age. Copy: `remote.py:4603`.
- `tree_purge.py:160-169` DL 10 L. _chunks and its CHUNK_SIZE of 200 are defined again. Copy: `tree_compactor.py:160`.
- `usage.py:435-505` DC 71 M. compute_user_storage_items ranks top items across categories for GET /usage/storage/items.
- `workspace_store.py:144-166` DC 23 M. WorkspaceStore.set_budget has no production caller.
- Small: `agent_run_store.py` 19-25 DL 6; `artifacts.py` 2038-2047 DL 9; `artifacts_metrics.py` 57-66 DL 9; `checkpoint_store.py` 59-154 NL 4 M; `dataset_library.py` 187-195 DC 9; `migrate.py` 91-98 DC 8; `preflights.py` 183-184 DC 1, 187-192 DL 2; `remote.py` 1568-1578 DL 9, 1770-1773 DC 4, 2163-2163 IC 1, 2323-2323 DL 1, 3041-3050 DL 6, 3241-3242 DL 2, 4412-4421 DL 5, 4650-4652 IC 3, 4705-4707 IC 3; `tree_purge.py` 880-888 DL 6

### `backend/core/storage/tests` (1,858 lines)

- `conftest.py:1-371` DC 371 L. The storage FakeJobStore and its store fixture serve only test_jobstore_contract.py. Every other storage test module that uses a store fixture defines its own.
- `test_add_account_skills_migration.py:58-115` DL 48 L. _load, the conn schema fixture and _shape are copies of the sibling migration test; only the schema prefix and table name differ. Copy: `test_add_account_skill_deletions_migration.py:47`.
- `test_add_chat_environments_migration.py:39-72` DL 30 L. The same migration loader and throwaway-schema conn fixture are pasted again. Copy: `test_add_account_skill_deletions_migration.py:47`.
- `test_add_chat_extra_repositories_migration.py:34-64` DL 27 L. The same migration loader and throwaway-schema conn fixture are pasted again. Copy: `test_add_account_skill_deletions_migration.py:47`.
- `test_add_chat_pull_requests_migration.py:36-66` DL 27 L. The same migration loader and throwaway-schema conn fixture are pasted again. Copy: `test_add_account_skill_deletions_migration.py:47`.
- `test_add_chat_repository_config_migration.py:35-65` DL 27 L. The same migration loader and throwaway-schema conn fixture are pasted again. Copy: `test_add_account_skill_deletions_migration.py:47`.
- `test_artifacts_metrics.py:158-196` RT 20 L. Five tests of the 7-day window (inside, after, exactly at the end, at the write, before) repeat one arrange and assert with another time offset.
- `test_artifacts_store.py:1459-1475` DL 14 L. The FakeSession Postgres recorder and the advisory-lock SQL assertion are pasted a second time for _lock_user_library. Copy: `test_artifacts_store.py:799`.
- `test_delete_all_runs_migration.py:39-50` DL 10 L. This file defines its own importlib migration loader. Copy: `test_drop_dspy_runs_migration.py:37`.
- `test_delete_all_runs_migration.py:384-405` DL 18 L. _reserve_concurrently writes out a full execution_operations row by hand. Copy: `test_delete_all_runs_migration.py:504`.
- `test_delete_all_runs_migration.py:547-564` DL 15 L. The in-flight slices test inserts the budget-b row again with all its columns. Copy: `test_delete_all_runs_migration.py:427`.
- `test_delete_tagging_autotag_jobs_migration.py:51-77` DL 20 L. Private copies of the migration loader and of the _run upgrade/downgrade helper. Copy: `test_drop_grid_pair_schema_migration.py:36`.
- `test_drop_grid_pair_schema_migration.py:36-47` DL 10 L. Another private copy of the importlib migration loader. Copy: `test_drop_dspy_runs_migration.py:37`.
- `test_drop_grid_pair_schema_migration.py:66-92` DL 18 L. The fixture rebuilds the old grid shape: jobs columns, index, job_logs column and the grid_pair_results table. Copy: `test_drop_dspy_runs_migration.py:68`.
- `test_drop_run_folder_tables_migration.py:37-68` DL 26 L. Copies of _load(filename) and _run(connection, module, step). Copy: `test_drop_intake_interview_tables_migration.py:40`.
- `test_drop_run_folder_tables_migration.py:117-152` DL 30 L. Copies of _shape and _existing, which reflect columns, keys and indexes for a tuple of tables. Copy: `test_drop_intake_interview_tables_migration.py:142`.
- `test_drop_tagging_tables_migration.py:50-85` DL 26 L. Copies of _load(filename) and _run(connection, module, step). Copy: `test_drop_run_folder_tables_migration.py:37`.
- `test_drop_tagging_tables_migration.py:118-175` DL 50 L. _seed and _ids repeat the auto-tag and live jobs, their side rows and the shared tagging session. Copy: `test_delete_tagging_autotag_jobs_migration.py:141`.
- `test_drop_tagging_tables_migration.py:178-222` DL 36 L. Copies of _existing and _shape for the tagging tables. Copy: `test_drop_intake_interview_tables_migration.py:142`.
- `test_effect_store.py:503-516` DL 10 L. The rollback Postgres test repeats the two-store setup, step commit, flush and close of the test before it. Copy: `test_effect_store.py:488`.
- `test_jobstore_contract.py:1-517` TF 474 L. The whole contract suite runs only against FakeJobStore, an in-memory fake defined in the conftest next to it. No production store is exercised.
- `test_jobstore_contract.py:475-517` TF 43 L. Three tests check that isinstance on a runtime_checkable Protocol rejects empty or partial classes and accepts a full generated class.
- `test_remote_jobstore.py:148-157` NW 10 L. _parse_iso_datetime only forwards to datetime.fromisoformat and has one caller.
- `test_remote_jobstore.py:191-200` RT 10 L. test_create_job_is_retrievable creates a job and asserts job_exists. Copy: `test_remote_jobstore.py:269`.
- `test_remote_jobstore.py:288-309` RT 22 L. test_update_job_status_field and test_update_job_message_field each set one field and read it back. Copy: `test_remote_jobstore.py:310`.
- `test_remote_jobstore.py:691-712` RT 10 L. One test asserts the delete_jobs count for two jobs, and the next asserts the same two-job deletion removed them.
- `test_remote_jobstore.py:1966-1984` DL 12 L. The manual resume test repeats the sequence: recovering run, bill before checkpoint, move the checkpoint time, bill after checkpoint. Copy: `test_remote_jobstore.py:1672`.
- `test_remote_jobstore.py:2176-2206` DL 10 L. The second sweeper race test repeats the notification capture, the job setup and the budget-reached patch of the test before it. Copy: `test_remote_jobstore.py:2133`.
- `test_remote_jobstore.py:2277-2304` DL 12 L. _fund_without_checkpoint repeats the customer row, budget creation, attach and update_job steps of _fund_checkpoint. Copy: `test_remote_jobstore.py:97`.
- `test_remote_jobstore.py:2320-2329` RT 10 L. test_recover_orphaned_jobs_fails_validating_job checks that an unfunded validating job becomes failed. Copy: `test_remote_jobstore.py:2055`.
- `test_remote_jobstore.py:2403-2412` RT 10 L. test_recover_pending_jobs_returns_list_of_strings only checks isinstance list and str on the result.
- `test_remote_jobstore.py:2555-2574` RT 11 L. Two tests raise the same ValueError for an unknown update_job field; one matches 'Unknown field', the other matches the field name. Copy: `test_remote_jobstore.py:2577`.
- `test_remote_jobstore.py:2855-2869` RT 15 L. test_progress_eviction_count_stays_at_cap records 5 events with cap 3 and asserts count 3. Copy: `test_remote_jobstore.py:2946`.
- `test_remote_jobstore.py:2900-2922` RT 23 L. test_progress_eviction_structural_dropped_only_as_last_resort checks that the oldest unkeyed structural row goes when nothing else can. Copy: `test_remote_jobstore.py:2718`.
- `test_remote_jobstore.py:3045-3055` RT 11 L. test_find_job_by_idempotency_key_returns_prior_submission checks one user and key lookup. Copy: `test_remote_jobstore.py:3058`.
- `test_remote_jobstore.py:3092-3113` RT 10 L. First-caller-wins and second-caller-loses are two tests of one claim_completion_notification sequence.
- `test_remote_jobstore.py:3347-3356` RT 10 L. test_delete_job_removes_checkpoints saves a checkpoint, deletes the job and asserts it is gone. Copy: `test_remote_jobstore.py:3249`.
- `test_remote_jobstore_postgres.py:884-923` DL 28 M. _fund_checkpoint is copied from the SQLite job store tests: same wallet row, budget attach, payload, GEPAState pickle and manifest. Copy: `test_remote_jobstore.py:97`.
- `test_run_call_store.py:360-445` DL 10 L. Five tests repeat the same block that opens a session, adds a running JobModel job-1 and commits, then build _job_store. Copy: `test_run_call_store.py:352`.
- `test_shard_map.py:910-927` DL 14 L. The crash stand-in for _apply and the flush/close pair that expects 'killed' are copied from the earlier recovery test. Copy: `test_shard_map.py:398`.
- `test_step_log_store.py:378-390` RT 13 L. test_a_retry_after_the_flush_reads_the_first_body commits, flushes, retries with another body and reads the first body. Copy: `test_step_log_store.py:353`.
- `test_step_log_store.py:1201-1221` DL 10 M. claim_and_fail, which inserts the sweep's claim row, restores _apply and raises OperationalError, is written three times. Copy: `test_step_log_store.py:1124`.
- `test_step_log_store.py:1281-1293` DL 10 L. note_wait, which sets an event and then calls the waiter's real wait, is defined twice with the same docstring. Copy: `test_step_log_store.py:1151`.
- `test_step_log_store.py:1392-1407` DL 12 L. Nested claim_and_fail inserts the sweep claim row, restores _apply and raises OperationalError. Copy: `test_step_log_store.py:1343`.
- `test_tree_compactor.py:962-977` DL 13 L. Test defines its own SQL statement recorder with listen and remove calls. Copy: `test_tree_compactor.py:982`.
- `test_tree_compactor.py:2318-2351` DL 20 M. postgres_engine fixture creates a random schema, the same five tables and jobs, then drops the schema. Copy: `test_step_log_store.py:2363`.
- `test_tree_compactor.py:2993-3024` RT 20 M. Shard copy of the test that a newer marked pack comes before a full window of older packs. Copy: `test_tree_compactor.py:1439`.
- `test_tree_purge.py:1209-1223` RT 15 L. Test that a DeleteObjects Errors response raises TreePurgeError with the sorted failed keys. Copy: `test_tree_purge.py:1334`.
- `test_usage.py:258-303` RT 46 L. Five storage-items tests that cover only compute_user_storage_items.
- Small: `test_artifacts_store.py` 1418-1418 TF 1; `test_drop_grid_pair_schema_migration.py` 171-184 RT 7; `test_drop_tagging_tables_migration.py` 118-175 DL 8; `test_migrate.py` 391-396 DL 4; `test_remote_jobstore.py` 164-167 IC 3; `test_shard_map.py` 1229-1232 DL 3, 1489-1492 DL 3, 1629-1635 DL 4; `test_step_log_store.py` 315-317 DL 2, 658-665 OT 3, 1758-1764 NW 6, 2121-2130 DL 9, 2198-2201 TF 4; `test_storage_version.py` 118-122 TF 5; `test_tree_compactor.py` 308-311 DL 3, 2510-2519 DL 6; `test_tree_purge.py` 472-473 OT 2, 534-540 DL 7, 581-587 DL 7, 595-602 RT 8, 823-829 DL 7; `test_tree_store.py` 137-145 RT 9

### `backend/core/tests` (64 lines)

- `test_config.py:54-72` RT 19 L. test_the_default_settings_build_the_async_bridge repeats the Vercel bridge check in test_sandbox.py. Copy: `backend/core/service_gateway/optimization/blackbox/tests/test_sandbox.py:285`.
- `test_config_local_mode.py:111-123` RT 13 L. test_sandbox_image_must_be_a_digest checks one refused name and one accepted digest. Copy: `test_config_local_mode.py:134`.
- `test_config_local_mode.py:216-226` NL 11 L. test_old_cli_relay_env_var_is_ignored checks that a removed setting stays removed.
- `test_config_local_mode.py:251-261` NL 11 L. test_old_droid_bin_env_var_is_ignored checks that a removed setting stays removed.
- Small: `test_config.py` 43-51 NL 9; `test_sharding.py` 107-107 TF 1

### `backend/core/worker` (961 lines)

- `actors.py:235-276` NW 40 M. Workspace.start_run repeats Run.__init__'s nine parameters and docs, and only forwards them, with one Decimal conversion.
- `actors.py:477-499` DC 23 M. Run.end_generation, with the population, champion, generation and next_generation state, is called only from tests.
- `actors.py:790-805` DC 16 L. Agent._check_fence has no caller anywhere in backend, tests included.
- `checkpoint_compat.py:110-122` DC 13 L. runtime_identity builds python, dependencies and gepa_revision, but its only caller reads just source_sha256.
- `continuous.py:290-306` NL 17 M. _OLD_SWITCHES and upgrade_switches map the pre-SKY-100 models switch on every read.
- `continuous.py:499-512` OA 12 L. held_out_fingerprint only guards on is_repo_payload and calls _repo_held_out_fingerprint, which has no other caller.
- `continuous.py:554-564` NW 11 L. _incumbent only forwards to job_store.get_job(id, include_payload=True) and has one caller.
- `continuous.py:622-640` OA 18 L. _cycle_payload copies the request, then forwards to _repo_cycle_payload, its only callee and that function's only caller.
- `continuous.py:1070-1079` NW 10 L. _workflow ignores its payload argument and always returns _BLACKBOX_WORKFLOW.
- `engine.py:479-502` NL 14 M. _get_next_job keeps a branch that runs a hinted id directly when the store has no claim_next_job, with a long docstring about it.
- `engine.py:2532-2558` OA 14 L. _persist_gepa_checkpoint only forwards to _persist_one_checkpoint with pair_index=-1.
- `engine_loop.py:1512-1530` DL 13 L. _file_ids repeats the recursive walk of _files and differs only in yielding the object id. Copy: `engine_loop.py:1492`.
- `engine_loop.py:1647-1664` DL 16 L. _refuse_hidden uses its own recursive generator _below to test each path under a folder for a hidden hash. Copy: `engine_loop.py:1347`.
- `hardening_runner.py:464-473` OA 10 M. RepoHardeningRunner.preflight always returns an empty list to satisfy the HardeningRunner protocol.
- `hardening_runner.py:1254-1301` DL 14 L. store_live_sessions and store_job_direction repeat the same body: lock the row, check the claim, merge one key into row.job, commit. Copy: `hardening_runner.py:1279`.
- `hardening_runner.py:1611-1625` DL 15 L. _ended ends a job as failed: deep copy, set status and error, set reserved_usd to spent_usd. Copy: `hardening_job.py:286`.
- `isolated_runner.py:60-80` DC 21 L. _export_checkpoints, which mirrors gepa_state.bin out of the guest box.
- `isolated_runner.py:114-123` DL 10 L. _is_blackbox_family wraps a single equality on _optimization_type and has one production caller. Copy: `isolated_runner.py:140`.
- `isolated_runner.py:173-214` DC 26 M. Checkpoint restore loop, monitor thread, export branches, and the run_service_in_subprocess else branch in main().
- `local_folder.py:1453-1473` NL 21 L. Hand-kept __all__ list at the end of the module.
- `repo_staging.py:1052-1072` DL 19 L. The inner ask() of _route_asker repeats the inner ask() of _setup_asker: build a chat body, dispatch_guest, check 2xx, return _reply_text. Copy: `repo_staging.py:1052`.
- `sandbox_protocol.py:13-142` CR 127 L. A 130-line changelog of protocols 13 to 44 sits above READABLE_PROTOCOLS.
- `sandbox_protocol.py:145-159` NL 15 L. Five minimum-protocol constants for protocols 16 to 21.
- `scoped_relay.py:523-584` DL 45 H. Nested send() copies the pinned, no-redirect, size-capped HTTP send with header assembly and MCP event-stream handling. Copy: `backend/core/service_gateway/optimization/blackbox/repo_scorer.py:1959`.
- `scoped_relay.py:714-921` DC 208 M. model_forwarder, with _mcp_name, _service_path_safe, _forward_mcp and _close_gateway_stream, which only it uses.
- `vercel_dspy.py:44-60` DC 17 L. OUTCOME, FILE_PROPOSER, COMMAND_METRIC, DIRECTION and SCORE_DIRECTION image messages. The five gate calls at 334-338 and the matching imports go too.
- `vercel_dspy.py:173-274` DC 102 L. Five per-feature image gates: _require_outcome_support, _require_file_proposer_support, _require_command_metric_support, _require_direction_support, _require_score_direction_support.
- Small: `checkpoint_compat.py` 320-324 NL 5; `engine.py` 321-326 IC 5, 396-399 NL 4, 447-450 NL 3 M, 563-564 NL 2, 1062-1062 IC 1 M, 1110-1114 DL 4, 1181-1195 DC 9, 1346-1352 NL 4 M, 2690-2731 NL 9 M; `hardening_runner.py` 983-988 IC 6; `loop_host.py` 171-173 OA 3; `repo_gate.py` 178-184 IC 4; `repo_staging.py` 504-509 DL 3, 2115-2123 IC 9, 2928-2929 IC 2, 3050-3051 IC 2, 4498-4501 DL 3; `scoped_relay.py` 362-372 DL 8; `step_recovery.py` 61-81 IC 6; `vercel_dspy.py` 173-276 IC 2

### `backend/core/worker/tests` (2,066 lines)

- `test_actors.py:780-797` DL 17 L. A hand-written flaky settle that fails once and then runs the real call. Copy: `test_actors.py:143`.
- `test_actors.py:898-921` DL 22 L. A hand-written mark_dispatched that commits once and then loses its reply. Copy: `test_actors.py:143`.
- `test_actors.py:938-973` DL 19 L. A hand-written release that fails its first call. Copy: `test_actors.py:143`.
- `test_actors.py:991-1028` DL 19 L. The same first-call-fails release fake, written again in the close-race test. Copy: `test_actors.py:143`.
- `test_actors.py:1065-1086` DL 21 L. A hand-written release_slices that fails its first call. Copy: `test_actors.py:143`.
- `test_actors.py:1100-1122` DL 22 L. A hand-written reserve_lease that commits once and then loses its reply. Copy: `test_actors.py:143`.
- `test_actors.py:1303-1557` DL 38 L. Six tests each define the same nested work() that appends to calls and returns _model_step(). Copy: `test_actors.py:334`.
- `test_actors.py:1410-1426` DL 14 L. The counted_reserve_lease wrapper is copied in full from an earlier test. Copy: `test_actors.py:1224`.
- `test_artifact_job.py:643-906` DL 12 L. Three more copies of the chat fake that records the body and returns the next scripted reply. Copy: `test_artifact_job.py:604`.
- `test_chat_schedules.py:424-437` RT 14 L. test_a_late_reply_of_a_lost_single_run_is_done repeats the ok case of test_only_a_finished_late_single_run_cannot_be_resumed. Copy: `test_chat_schedules.py:452`.
- `test_engine_lifecycle.py:1-16` CR 15 L. The module docstring inventories the tested methods and says 'skipped by the prior agent'.
- `test_engine_lifecycle.py:138-159` RT 22 L. test_drain_parses_log_timestamp_to_datetime repeats the log-event routing test to check the timestamp. Copy: `test_engine_lifecycle.py:112`.
- `test_engine_lifecycle.py:332-341` RT 10 L. test_terminate_run_process_does_not_call_kill_when_terminate_succeeds repeats the graceful-exit test with the same fake process. Copy: `test_engine_lifecycle.py:306`.
- `test_engine_lifecycle.py:357-369` TF 13 L. The no-kill-method test asserts only that its own MagicMock spec has no kill attribute.
- `test_engine_lifecycle.py:372-439` RT 38 L. Four submit_job tests repeat the same MagicMock setup and call to assert one effect each.
- `test_engine_lifecycle.py:507-521` RT 15 L. Two tests check the test-only helper reset_worker_for_tests; the idempotent one has no assertion. Copy: `test_engine_lifecycle.py:524`.
- `test_engine_lifecycle.py:538-558` IC 21 L. The test replaces settings with a fake whose cancel_poll_interval is 'not-a-float' to reach the ValueError fallback.
- `test_engine_lifecycle.py:851-879` DL 20 L. commit_then_raise and broken_read are copied in full, docstrings included, from two earlier park tests. Copy: `test_engine_lifecycle.py:722`.
- `test_engine_loop.py:77-149` DL 55 L. The worker-died error and the engine, step_log, trees and owner fixtures repeat test_best_of_n. Copy: `backend/core/service_gateway/optimization/blackbox/tests/test_best_of_n.py:617`.
- `test_engine_loop.py:957-978` RT 19 L. test_a_run_closed_on_the_actor_opens_no_box is a copy of test_a_closed_loop_opens_no_box. Copy: `test_engine_loop.py:933`.
- `test_engine_loop.py:981-1014` RT 28 L. test_an_agent_that_does_not_open_stops_the_loop repeats the agent-open database error test with ValueError in place of OperationalError. Copy: `test_engine_loop.py:728`.
- `test_engine_loop.py:1410-1443` DL 18 L. _OtherCandidateLaneEngine and _OtherScoreLaneEngine are full subclasses that each change one field of the parent's result; _BelowZeroLaneEngine does the same. Copy: `test_engine_loop.py:1325`.
- `test_engine_loop.py:3423-3450` RT 22 L. Unknown-bill and billed model failure tests repeat the live halves of the two tests that follow them. Copy: `test_engine_loop.py:3453`.
- `test_engine_loop.py:3704-3716` RT 13 L. Test that put_files drops .git entries from an unchanged folder, one level deep. Copy: `test_engine_loop.py:3719`.
- `test_engine_process_job.py:84-109` RT 11 L. The None-payload and empty-dict-payload tests are identical except for the payload value.
- `test_engine_process_job.py:165-216` RT 24 L. Invalid-JSON and non-dict-JSON payload_overview tests repeat the same 25-line body with a different overview string.
- `test_engine_process_job.py:269-386` RT 28 L. SIGKILL, infrastructure-event and deterministic-event tests repeat the same seed, context, patch and assert body.
- `test_engine_process_job.py:620-661` RT 18 L. SystemExit and KeyboardInterrupt tests are copies that differ only in the raised exception.
- `test_engine_process_job.py:664-677` DL 10 L. _stall_ctx rebuilds the fake mp context by hand; the watchdog tests at 718-724 and 745-750 do so again. Copy: `mocks.py:130`.
- `test_engine_process_job.py:1963-2026` DL 38 L. The no-version run-gate test copies the archive packing, request, job seeding, gateway mock, gate spy and a 13-patch ExitStack from the previous gate test. Copy: `test_engine_process_job.py:1884`.
- `test_hardening_job.py:557-568` DL 10 L. Refused-hold test spells out the whole run_hardening_job call only to replace one callable. Copy: `test_hardening_job.py:339`.
- `test_hardening_job.py:631-642` DL 10 L. Broken-sandbox test repeats the full run_hardening_job argument list to pass another runner_factory. Copy: `test_hardening_job.py:339`.
- `test_hardening_job.py:886-897` DL 10 L. Staging-failure test repeats the full run_hardening_job argument list to pass another stage function. Copy: `test_hardening_job.py:339`.
- `test_hardening_runner.py:798-812` DL 14 L. The exploit, job, round and reference setup repeats the test above it. Copy: `test_hardening_runner.py:760`.
- `test_hardening_runner.py:908-945` DL 14 L. Two tests build HardeningMeter by hand with the same arguments that the _meter helper sets. _spend at 247 does it too. Copy: `test_hardening_runner.py:836`.
- `test_hardening_runner.py:1723-1740` DL 17 L. _fake_pi_turn repeats _fake_turn from the sessions tests: the same complete/call_tool loop and the same docstring. Copy: `test_hardening_sessions.py:36`.
- `test_hardening_runner.py:2265-2289` DL 24 L. The local class Gateway (keep meter, return payload, close nothing) is an exact copy of the class in the require_version test. Copy: `test_hardening_runner.py:1663`.
- `test_hardening_runner.py:2320-2386` RT 50 L. The user-image refusal test copies the command-metric refusal test: same Gateway fake, patches, workspace and open call. Only the ascent.toml text and the error match differ. Copy: `test_hardening_runner.py:2252`.
- `test_local_folder.py:455-486` DL 12 M. The new-pack race test repeats the _Paused path class and the paused() switch from the reuse race test. Copy: `test_local_folder.py:356`.
- `test_local_folder.py:1239-1262` RT 19 L. The file-to-folder refusal test has the same body as the folder-to-file test. Only the starting files, the patch and the match text differ. Copy: `test_local_folder.py:1199`.
- `test_loop_host.py:111-183` DL 50 L. A third copy of the worker-died error and the engine, step_log, trees and owner fixtures. Copy: `backend/core/service_gateway/optimization/blackbox/tests/test_best_of_n.py:617`.
- `test_loop_host.py:614-631` RT 16 L. The scorer-bug test has the same body and asserts as the permanent-error test. Only the error is ValueError instead of ServiceError. Copy: `test_loop_host.py:556`.
- `test_loop_host.py:860-872` DL 12 L. The managed-call test defines a local provider that records requests and returns _reply. Copy: `test_loop_host.py:1118`.
- `test_loop_host.py:901-913` DL 12 L. The data-policy test holds the same local recording provider again. Copy: `test_loop_host.py:1118`.
- `test_loop_host.py:931-943` DL 12 L. The short-model-name test holds the same local recording provider again. Copy: `test_loop_host.py:1118`.
- `test_loop_host.py:956-968` DL 12 L. The expensive-model test holds the same local recording provider again. Copy: `test_loop_host.py:1118`.
- `test_loop_host.py:1584-1595` RT 12 L. test_a_custom_byok_endpoint_on_a_private_address_is_refused uses the same setup and the same pytest.raises as the later no-open-client test. Copy: `test_loop_host.py:1735`.
- `test_loop_host.py:1847-1870` DL 12 L. Second local _Model stub, the same four loop_host monkeypatches and the same run_loop_job payload as the test directly above. Copy: `test_loop_host.py:1791`.
- `test_loop_host.py:2380-2426` DL 14 L. record_open and the one-command strategy fake are copied from the preceding long-limit box test. Copy: `test_loop_host.py:2316`.
- `test_repo_gate.py:487-517` RT 15 L. Three proposer tests (network list, empty network, entry and setup) have the same body: pack one TOML and expect check_repository to return []. Copy: `test_repo_gate.py:349`.
- `test_repo_gate.py:706-731` DL 12 L. Two link tests build a tar with one file and one symlink by hand. Copy: `test_repo_gate.py:740`.
- `test_repo_staging.py:437-449` DL 12 L. The test patches resolve_repo_secrets, github_token and fetch_snapshot, then calls stage_repository by hand. Copy: `test_repo_staging.py:444`.
- `test_repo_staging.py:770-794` RT 25 L. test_a_headed_proposer_mcp_server_fails_the_setup_check and its _PROPOSER_HEADED_MCP fixture, which nothing else uses. Copy: `test_repo_staging.py:715`.
- `test_repo_staging.py:2811-2987` DL 38 L. Three nested bind_mcp_relay fakes, each with a docstring and monkeypatched onto _Gateway, plus a _ConnectorGateway method Copy: `test_repo_staging.py:2895`.
- `test_repo_staging.py:3643-3656` NL 14 L. _STALE_ILLEGAL_EDIT and test_an_old_judge_rejection_no_longer_blocks_publishing
- `test_repo_staging.py:4924-4938` DL 12 L. Nested fake_open pull-request recorder in _publish_hardened Copy: `test_repo_staging.py:3864`.
- `test_repo_staging.py:6289-6303` DL 12 L. Third nested fake_open pull-request recorder Copy: `test_repo_staging.py:4924`.
- `test_repo_staging.py:6401-6570` DL 18 L. Stage, build result, add_run_record, finally cleanup block repeated in each record test Copy: `test_repo_staging.py:5882`.
- `test_repo_staging.py:6415-6430` RT 16 L. test_a_huge_integer_target_gives_no_record_and_the_text_still_writes Copy: `test_repo_staging.py:6129`.
- `test_repo_staging.py:8112-8200` DL 15 L. open_box wrappers that change one session attribute only for the `:metric` check box are written twice, with a third variant at 8514. Copy: `test_repo_staging.py:8186`.
- `test_repo_staging.py:8225-8384` DL 35 L. Three tests each define an open_box wrapper plus a nested run override that intercepts `ascent check` and delegates everything else. Copy: `test_repo_staging.py:8290`.
- `test_repo_staging.py:9371-9437` DL 12 L. The Linux skip, _base_executable lookup and `-I -S -c` subprocess call for _PATH_SCRIPT are repeated in each path-script test. Copy: `test_repo_staging.py:10490`.
- `test_repo_staging.py:10300-10309` TF 10 L. test_the_probe_reads_the_vendor_pam_and_sudo_folders asserts that source lines and constants contain given literals.
- `test_sandbox_image_wire.py:39-58` CR 18 L. A twenty-line changelog of what each older image protocol did sits inside a test that only pins 44.
- `test_sandbox_protocol.py:22-94` DC 73 L. REQUEST_SHAPES keeps shape hashes and change notes for protocols 4 to 43.
- `test_scoped_relay.py:82-99` RT 18 L. test_the_evaluator_waits_for_the_repository_setup checks only model_forwarder's evaluator timeout.
- `test_step_recovery.py:1915-1941` DL 15 L. The run setup and the nested other_sweep_first hook repeat the previous test. Copy: `test_step_recovery.py:1868`.
- `test_step_recovery.py:1929-1941` DL 12 L. Nested other_sweep_first() hook copied from the test before it. Copy: `test_step_recovery.py:1878`.
- `test_step_recovery.py:2019-2095` RT 77 M. test_a_stale_sweep_leaves_alone_a_run_that_the_user_cancelled Copy: `test_step_recovery.py:2098`.
- `test_step_recovery.py:2612-2624` DL 12 L. Nested waived() spy that flags the sweep's last budget read, copied in four tests (2043, 2121, 2612, 2991). Copy: `test_step_recovery.py:2121`.
- `test_step_recovery.py:2931-2942` DL 11 L. Identical reserve plus mark_dispatched block for the 'in-flight' operation. Copy: `test_step_recovery.py:2528`.
- `test_subprocess_runner.py:92-122` RT 19 L. Three log-handler tests that each emit one record and check one field: type, message, logger.
- `test_subprocess_runner.py:252-262` RT 11 L. test_run_service_in_subprocess_happy_path_emits_result_event Copy: `test_subprocess_runner.py:310`.
- `test_vercel_dspy.py:157-184` RT 28 L. test_an_image_before_the_current_protocol_is_refused_at_the_probe Copy: `test_vercel_dspy.py:796`.
- `test_vercel_dspy.py:187-421` NL 235 L. Tests that call the dead gates directly with protocols 12 to 20, plus five 'current image runs' tests that assert a gate message is absent.
- `test_vercel_dspy.py:844-866` DL 22 L. Local Runtime class that only returns the fake session. Copy: `test_vercel_dspy.py:170`.
- `test_vercel_dspy.py:1022-1051` RT 14 L. Deadline tests for elapsed 181 and elapsed 180 have identical bodies and assertions.
- `test_worker_state.py:275-284` TF 10 L. test_cancel_job_sets_event_for_processing_job has no assertion.
- `test_worker_state.py:326-350` RT 25 L. queue_size parametrized over 1, 3, 5; active_jobs count; active_jobs decrement on mark done. Copy: `test_worker_state.py:77`.
- `test_worker_state.py:353-388` TF 36 L. test_get_next_job_remove_and_add_are_atomic starts its observer only after _get_next_job returned.
- `test_worker_state.py:391-425` RT 35 L. test_cancel_job_cannot_miss_job_being_dequeued and test_get_next_job_queue_state_is_consistent_throughout Copy: `test_worker_state.py:285`.
- Small: `test_budget_probe.py` 176-180 DL 4; `test_engine_lifecycle.py` 442-448 RT 7, 476-483 RT 8; `test_engine_loop.py` 800-805 RT 5, 2124-2129 OA 6; `test_engine_process_job.py` 588-595 TF 8; `test_isolated_runner.py` 76-82 DL 6; `test_local_folder.py` 917-920 DL 3; `test_loop_host.py` 2748-2750 DL 3; `test_repo_gate.py` 443-450 RT 7, 631-640 RT 4, 1078-1090 RT 8; `test_repo_staging.py` 1686-1696 DL 9, 1934-1942 DL 8, 2151-2156 DL 5, 2757-2762 DL 5, 6260-6263 DL 4, 6649-6656 OA 4, 7817-7828 DL 9, 11298-11308 DL 9; `test_run_deadline_override.py` 170-172 NL 3, 187-191 RT 5; `test_sandbox_image_wire.py` 65-67 TF 3; `test_scoped_relay.py` 219-226 RT 8; `test_step_recovery.py` 1566-1570 DL 5, 2426-2431 DL 5; `test_subprocess_runner.py` 83-89 RT 7; `test_vercel_dspy.py` 566-574 DL 7; `test_worker_state.py` 244-251 RT 8, 293-300 RT 8

### `backend/load_tests/lib` (32 lines)

- `db.py:77-96` DC 20 L. list_jobs_by_username
- `metrics.py:95-106` DC 12 L. ScenarioMetrics.add_extra

### `backend/load_tests/scenarios` (31 lines)

- `failure_injection.py:126-167` DL 14 L. _submit repeats the POST /run call, the transport-error handling, the 201 check and the optimization_id parse. Copy: `full_lifecycle.py:46`.
- `submission_burst.py:204-213` OA 10 L. _iter_default_usernames is a one-use function that returns one generator expression, which its caller turns into a list.
- Small: `full_lifecycle.py` 200-206 DL 4; `mixed_realistic.py` 524-534 DL 3

### `backend/scripts` (14 lines)

- `agent_driver.py:73-102` DL 14 M. mint_token and _b64url build the same HS256 backend session JWT by hand as the load-test build_token. Copy: `backend/load_tests/lib/auth.py:44`.

### `backend/tests` (60 lines)

- `locustfile.py:81-118` DC 38 L. Both locust write tasks post to /run with an old DSPy payload.
- `mocks.py:12-58` OA 22 L. registry/app override parameters and two one-line MagicMock factories.

### `backend/tests/unit` (597 lines)

- `test_config.py:84-177` TF 84 L. One test per Settings field repeats its default literal (threads, poll interval, dirs, host, port, pool).
- `test_config.py:337-387` RT 51 L. One env-override test per field: port, CORS origins, admin usernames, max jobs, quota JSON.
- `test_config.py:411-460` RT 30 L. Four near-identical cors_origins_list tests: whitespace, empty entries, single origin, empty string.
- `test_config.py:470-519` RT 30 L. Four near-identical admin_usernames_set CSV tests.
- `test_config.py:522-595` RT 74 L. Separate get_user_quota tests for default, admin, int override, null override and admin override. Copy: `backend/core/api/tests/test_quota.py:17`.
- `test_config.py:646-686` RT 27 L. Port and poll-interval coercion tests, plus the valid quota JSON test. Copy: `test_config.py:324`.
- `test_config.py:881-907` NL 26 L. Tests that the RAILWAY_* names are ignored and that the fields default to empty.
- `test_cost_controls.py:167-193` NL 27 L. _HistoricalSubscriberStore and its test check that admission never calls has_pro_plan.
- `test_exceptions.py:70-88` TF 13 L. AppError tests for isinstance Exception, str(), and raise/catch.
- `test_exceptions.py:90-161` RT 56 L. Individual ServiceError and ValidationError tests for status, code, message, details, subclass and raise/catch.
- `test_load_test_capacity_gate.py:841-924` RT 34 L. The loop-start and replay-start failure tests for the chaos gate are almost the same code.
- `test_load_test_capacity_gate.py:1933-2006` RT 30 L. The one-kill-kind-missing and no-lost-cut chaos gate tests share the same fake run, patches and config.
- `test_load_test_capacity_gate.py:2090-2147` RT 26 L. Two zero-elapsed rate tests repeat the same process stubs and hand-written report dict. Copy: `test_load_test_capacity_gate.py:2758`.
- `test_load_test_capacity_gate.py:2232-2243` DL 11 L. _postgres_pass writes out a full shard report dict by hand. Copy: `test_load_test_capacity_gate.py:2758`.
- `test_load_test_capacity_gate.py:2655-2678` DL 18 L. Nested fail and reset_then_fail_cleanup helpers are written again. Copy: `test_load_test_capacity_gate.py:2488`.
- `test_main_importable.py:21-30` RT 10 L. Three smoke tests: import does not raise, run_server is callable, app is not None.
- Small: `test_cost_controls.py` 96-103 IC 8, 159-166 IC 8; `test_main_importable.py` 71-77 RT 7; `test_provider_registry_parity.py` 45-49 TF 5; `test_rate_limit.py` 49-68 DC 8; `test_trajectory.py` 291-299 TF 9, 328-332 TF 5

### `benchmarks/agent_bench/bench` (269 lines)

- `fixtures.py:1097-1777` DL 110 L. Most seeded jobs hand-write a payload that repeats their own module, optimizer, column mapping, model and dataset id. Many also pass the default text/label column_mapping.
- `fixtures.py:1925-2026` DL 20 L. _grid_reasoning repeats _grid_bakeoff: the 25-key pair dict, the make_job call, the improvement calculation and the grid_result block. Copy: `fixtures.py:1782`.
- `handlers/blackbox.py:204-214` DL 10 L. _first_function has the same body as wizard._metric_function. Copy: `handlers/wizard.py:140`.
- `handlers/jobs.py:534-570` DL 12 L. The log-entry dict is written by hand in _reset_to_pending and _new_job, and also in clone_job (line 369) and blackbox.py:142. Copy: `fixtures.py:943`.
- `handlers/jobs.py:631-651` DL 17 L. _try_cancel and _try_delete repeat the status checks and mutations of cancel_job and delete_job. Copy: `handlers/jobs.py:203`.
- `tasks/account_robustness.py:64-78` DL 14 L. _find_job_id is written again: list 50 jobs, compare lower-cased names, return the id or None. Copy: `tasks/job_insight.py:20`.
- `world.py:131-144` DC 14 L. World.try_call is never called.
- Small: `checks.py` 51-55 DC 5, 108-114 DC 7, 148-152 DC 5; `fixtures.py` 219-960 CR 8, 1042-1056 IC 8, 2042-2046 DC 5; `handlers/account.py` 112-114 IC 2; `handlers/analytics.py` 93-108 DL 8; `handlers/datasets.py` 231-235 DL 4; `selftest.py` 20-28 DL 7, 325-326 OT 2; `task.py` 49-49 DC 1; `tasks/job_lifecycle.py` 18-20 DL 2; `tasks/run_setup.py` 28-32 DL 4; `validate.py` 20-23 DL 4

### `desktop/scripts` (4 lines)

- Small: `bundle-resources.mjs` 309-313 DL 4

### `desktop/src/main` (70 lines)

- `secrets.ts:73-89` DL 12 M. loadOrCreateSecrets writes a temp file, fsyncs, renames and fsyncs the folder by hand. writeStackSecrets repeats most of it at lines 130-139. Copy: `postgres.ts:299`.
- `step-timing.ts:6-22` DL 14 L. TimelineStep and Timeline are declared again with the same fields, and STARTUP_STEPS is re-exported. Copy: `desktop/src/shared/timeline.ts:6`.
- Small: `agent-browser.ts` 675-677 NW 3, 997-1000 NW 4; `agent-computer.ts` 240-255 DL 9; `app-url.ts` 24-26 DC 3, 54-56 DC 3; `container-runtime.ts` 45-52 DL 8; `folders.ts` 169-175 DL 4 M; `index.ts` 394-411 DL 2; `ports.ts` 27-36 DC 2; `supervisor.ts` 40-46 DC 6

### `desktop/src/preload` (14 lines)

- `index.ts:61-142` DL 14 L. The same subscribe and unsubscribe block (handler, ipcRenderer.on, return removeListener) is written for updates:status, updates:progress, browser:changed and computer:changed. Copy: `index.ts:17`.

### `desktop/src/renderer` (60 lines)

- `onboarding.css:884-910` DL 20 M. The wordmark svg, variant and letter rules repeat those in about.css. Copy: `about.css:91`.
- `onboarding.css:1291-1301` DL 11 L. The keyframes vt-fade-out and vt-fade-in repeat tl-fade-out and tl-fade-in exactly. Copy: `onboarding.css:1240`.
- `onboarding.ts:5-28` DL 14 L. The Kind union and the State shape repeat OnboardingKind, SignInPhase and OnboardingState from the main process. Copy: `desktop/src/main/supervisor.ts:14`.
- Small: `onboarding.css` 331-333 DC 3, 428-431 DC 4; `onboarding.ts` 619-630 DL 3, 832-832 DC 1; `wordmark.ts` 91-117 DL 4

### `desktop/test` (33 lines)

- Small: `agent-browser-cursor.test.ts` 7-10 DL 4; `agent-browser-electron.test.ts` 446-526 DL 3; `agent-computer.test.ts` 748-958 DL 7; `app-url.test.ts` 135-138 RT 4; `container-runtime.test.ts` 669-671 DL 2; `ports.test.ts` 31-34 DC 4; `theme.test.ts` 26-29 RT 4; `updater-feed.test.ts` 108-113 DL 5

### `frontend` (18 lines)

- `next.config.ts:100-112` DC 10 L. optimizePackageImports lists eight @fontsource-variable packages and @lobehub/icons.
- Small: `eslint.config.mjs` 7-10 DL 4, 137-140 DL 4

### `frontend/src` (21 lines)

- `sentry.edge.config.ts:3-26` DL 21 L. Edge and server Sentry configs are byte-identical except for one word in the first comment. Copy: `sentry.server.config.ts:3`.

### `frontend/src/app` (260 lines)

- `globals.css:56-75` DC 20 L. accordion-down and accordion-up keyframes in their own @theme inline block.
- `globals.css:76-123` DC 48 L. Keyframes cascadeDown, cascadeDownHyper and cascadeRightHyper.
- `globals.css:125-175` DC 51 L. Nine @custom-variant blocks: data-open, data-closed, data-checked, data-unchecked, data-selected, data-disabled, data-active, data-horizontal, data-vertical.
- `globals.css:817-828` DC 12 L. .scrollbar-thin webkit scrollbar variant.
- `globals.css:1302-1312` DC 11 L. Keyframes cardEntrance.
- `globals.css:1479-1514` DC 36 L. "3D PERSPECTIVE EFFECTS" section: .card-3d, .parallax-container, .parallax-slow, .parallax-fast.
- `globals.css:1756-1812` DC 57 L. .table-stack responsive card reflow for tables, with its comment.
- Small: `globals.css` 732-747 DL 9, 1026-1030 DC 5, 1546-1549 DC 4, 1660-1664 CR 5; `layout.tsx` 133-135 DL 2

### `frontend/src/app/api` (1 lines)

- Small: `email-signin/start/route.ts` 15-16 DL 1

### `frontend/src/app/artifacts` (30 lines)

- `share/[token]/page.tsx:20-59` DL 30 L. ArtifactSharePage is the dataset share page with another claim call and another redirect target. Copy: `frontend/src/app/datasets/share/[token]/page.tsx:22`.

### `frontend/src/app/chat` (137 lines)

- `cli-controls.client.test.tsx:14-95` DL 78 L. The whole jsdom bootstrap (globals, observers, matchMedia, scroll stubs, catalog) is a verbatim copy of the one in page.client.test.tsx. Copy: `page.client.test.tsx:14`.
- `cli-controls.client.test.tsx:151-202` DL 42 L. renderChat repeats the same eleven-provider tree and createRoot code as page.client.test.tsx. Copy: `page.client.test.tsx:164`.
- `cli-controls.render.test.ts:7-35` DL 17 L. Spawns a jiti child with the same stub path, env and aliases as page.render.test.ts. Copy: `page.render.test.ts:7`.

### `frontend/src/app/datasets` (30 lines)

- `share/[token]/page.tsx:23-62` DL 30 M. Share-link redeemer: same session wait, bearer attach, claim, cancel flag, failed screen and loading state as the optimization share page. Copy: `frontend/src/app/share/[token]/page.tsx:23`.

### `frontend/src/app/desktop` (5 lines)

- Small: `link/page.tsx` 22-27 DL 5

### `frontend/src/app/download` (4 lines)

- Small: `page.tsx` 46-51 DL 4

### `frontend/src/app/oauth` (17 lines)

- `[callbackId]/client.json/route.test.ts:13-29` DL 11 L. Self-spawning jiti block copied across route tests. Copy: `client.json/route.test.ts:14`.
- Small: `web/client.json/route.ts` 13-28 DL 6 M

### `frontend/src/features/agent-panel` (2,727 lines)

- `components/Carousel.tsx:20-241` OA 65 L. Seven optional props (title, bodyClassName, dotTone, jumpIndices, followJumps, framed, className) and their long docs; fluid is a flag every caller turns on.
- `components/Carousel.tsx:147-242` DC 25 L. Render branches for title, framed padding, non-fluid fixed height and coloured dot tones.
- `components/ChatHeader.tsx:249-284` DL 18 L. TitleField repeats RenameField: draft state, ended ref, focus and select effect, Enter/Escape/blur handling, max length and label. Copy: `components/ConversationDrawer.tsx:379`.
- `components/HooksCard.tsx:35-102` DL 18 L. Focus move and restore effect, Escape handler, motion.section shell and title row with a close button. Copy: `components/HotkeysCard.tsx:39`.
- `components/HotkeysCard.tsx:39-77` DL 18 L. Third copy of the slash-card focus effect, with the same animated section and header as HooksCard. Copy: `components/SessionStatsCard.tsx:48`.
- `components/SetupToolCards.tsx:61-131` DL 13 L. resultOf, argText, moreText, MoreRow and the SetupStep frame repeat ToolResultCards' resultOf, argText, moreText, MoreRow and ResultStep. Copy: `components/ToolResultCards.tsx:72`.
- `components/WizardNavCard.tsx:50-84` DL 14 L. NavRow is the same receipt row that WizardNoteCard writes inline: titled detail span, failed status, error label, and long text opened below. Copy: `components/WizardNoteCard.tsx:44`.
- `components/WorkspaceChip.tsx:397-411` DL 12 L. The load-branches effect (cancel flag, listGithubBranches, map to names and main, swallow error) is written in ExtraRepositoryChip, WorkspaceChip (150-163) and WorkspaceChangesCard. Copy: `components/WorkspaceChangesCard.tsx:501`.
- `components/approval-choices.client.test.tsx:593-605` DL 11 L. The native value setter, input event and form submit sequence is copied from the decline-note test. The data-option list mapping is also rewritten in several tests. Copy: `components/approval-choices.client.test.tsx:237`.
- `components/approval-choices.render.test.ts:1-26` DL 21 L. Copy-pasted jiti child spawner; only the test title and file name differ. Copy: `components/artifact-budget-card.render.test.ts:1`.
- `components/artifact-question-card.client.test.tsx:15-74` DL 26 M. Same CSS hook, JSDOM globals, matchMedia, navigator and catalog setup; only the observer stubs are specific. Copy: `components/artifact-budget-card.client.test.tsx:15`.
- `components/artifact-question-card.client.test.tsx:99-274` DL 40 L. Six tests repeat container creation, createRoot, the same question object, the act render and the Allow button lookup.
- `components/artifact-question-card.render.test.ts:1-26` DL 21 L. Copy-pasted jiti child spawner; only title and file name differ. Copy: `components/approval-choices.render.test.ts:1`.
- `components/chat-context-usage.client.test.tsx:15-47` DL 28 M. Copied JSDOM globals, ResizeObserver stub, navigator and catalog setup. Copy: `components/chat-mode-control.client.test.tsx:13`.
- `components/chat-context-usage.render.test.ts:1-26` DL 21 L. Copy-pasted jiti child spawner; only title and file name differ. Copy: `components/approval-choices.render.test.ts:1`.
- `components/chat-environments.client.test.tsx:16-72` DL 50 M. Copied CSS hook, JSDOM globals, ResizeObserver and matchMedia stubs, navigator and catalog setup. Copy: `components/chat-header.client.test.tsx:15`.
- `components/chat-environments.render.test.ts:1-27` DL 21 L. Copy-pasted jiti child spawner; only title, file name and timeout differ. Copy: `components/approval-choices.render.test.ts:1`.
- `components/chat-greeting.render.test.ts:1-27` DL 21 L. Copy-pasted jiti child spawner; only title, file name and timeout differ. Copy: `components/approval-choices.render.test.ts:1`.
- `components/chat-header.render.test.ts:1-27` DL 21 L. Copy-pasted jiti child spawner; only title, file name and timeout differ. Copy: `components/approval-choices.render.test.ts:1`.
- `components/chat-mode-control.client.test.tsx:13-43` DL 27 M. Copied JSDOM globals, ResizeObserver stub, navigator and catalog setup. Copy: `components/compaction-session.client.test.tsx:15`.
- `components/chat-mode-control.render.test.ts:1-26` DL 21 L. Copy-pasted jiti child spawner; only title and file name differ. Copy: `components/approval-choices.render.test.ts:1`.
- `components/cli-turn-parts.client.test.tsx:25-62` DL 33 L. Same DOM setup as tool-call-row, plus CustomEvent and a local-mode app env. Copy: `components/tool-call-row.client.test.tsx:22`.
- `components/cli-turn-parts.client.test.tsx:857-899` RT 18 L. Three limit-card tests share the same mount, flush, one-button check, sign-in change and two-button check.
- `components/cli-turn-parts.render.test.ts:1-26` DL 21 L. Copy-pasted jiti child spawner; only title and file name differ. Copy: `components/approval-choices.render.test.ts:1`.
- `components/code-run-panel.client.test.tsx:17-60` DL 11 L. CSS hook, JSDOM globals, matchMedia stub, navigator and catalog setup copied from the sibling tests. Copy: `components/cli-turn-parts.client.test.tsx:17`.
- `components/code-run-panel.client.test.tsx:25-60` DL 33 L. DOM setup is identical to tool-call-row. Copy: `components/tool-call-row.client.test.tsx:22`.
- `components/code-run-panel.render.test.ts:1-26` DL 21 L. Copy-pasted jiti child spawner; only title and file name differ. Copy: `components/approval-choices.render.test.ts:1`.
- `components/code-run-row.client.test.tsx:14-76` DL 48 L. CSS hook, JSDOM globals, matchMedia stub, catalog setup and mount helper are nearly identical to code-run-panel's test. Copy: `components/code-run-panel.client.test.tsx:17`.
- `components/code-run-row.render.test.ts:1-26` DL 21 L. Copy-pasted jiti child spawner; only title and file name differ. Copy: `components/approval-choices.render.test.ts:1`.
- `components/compaction-session.render.test.ts:1-26` DL 21 L. Copy-pasted jiti child spawner; only title and file name differ. Copy: `components/approval-choices.render.test.ts:1`.
- `components/computer-use.client.test.tsx:15-40` DL 20 M. Copied CSS hook, JSDOM globals, navigator and catalog setup. Copy: `components/cli-turn-parts.client.test.tsx:17`.
- `components/computer-use.render.test.ts:1-26` DL 21 L. Copy-pasted jiti child spawner. This copy drifted: it does not clear NODE_TEST_CONTEXT as most siblings do. Copy: `components/edited-files-card.render.test.ts:1`.
- `components/conversation-list.client.test.tsx:14-48` DL 29 M. Copied JSDOM globals, navigator, catalog and CSS loader hook setup. Copy: `components/chat-header.client.test.tsx:14`.
- `components/conversation-list.render.test.ts:1-27` DL 21 L. Copy-pasted jiti child spawner; only title, file name and timeout differ. Copy: `components/approval-choices.render.test.ts:1`.
- `components/dataset-upload-card.client.test.tsx:19-38` DL 14 M. Copied JSDOM globals, navigator and catalog setup. Copy: `components/chat-mode-control.client.test.tsx:13`.
- `components/dataset-upload-card.client.test.tsx:103-123` RT 19 L. Repeats the whole pick-and-attach flow only to check the second onConfirm argument. Copy: `components/dataset-upload-card.client.test.tsx:73`.
- `components/dataset-upload-card.client.test.tsx:127-300` DL 21 L. Three tests each define the same settle loop, and the deferred File.text override is written four times.
- `components/dataset-upload-card.render.test.ts:1-26` DL 21 L. Copy-pasted jiti child spawner; only title and file name differ. Copy: `components/approval-choices.render.test.ts:1`.
- `components/minimized-pill.render.test.ts:1-24` DL 18 L. Hand-copied jiti spawn runner; only the test file path differs from its siblings. Copy: `components/queued-comments.render.test.ts:1`.
- `components/queued-comments.client.test.tsx:14-36` DL 18 L. jsdom global setup repeated from the sibling client tests. Copy: `components/setup-card.client.test.tsx:15`.
- `components/queued-comments.render.test.ts:1-26` DL 21 L. Copied jiti spawn runner; only the path and title differ. Copy: `components/schedules.render.test.ts:1`.
- `components/rewind.render.test.ts:1-28` DL 22 L. Copied jiti spawn runner; only the path, title and timeout differ. Copy: `components/pull-request-follow-ups.render.test.ts:1`.
- `components/schedule-state.client.test.tsx:18-79` DL 56 L. The jsdom globals, matchMedia, ResizeObserver, message catalog and CSS load hook are copied line for line from schedules.client.test.tsx. Copy: `components/schedules.client.test.tsx:19`.
- `components/schedule-state.render.test.ts:1-26` DL 21 L. Copied jiti spawn runner; only the path and title differ. Copy: `components/schedules.render.test.ts:1`.
- `components/schedules.client.test.tsx:514-560` RT 30 M. Three ScheduleCard tests check whether Edit, Stop and the switch show for self-paced, expired, running and done schedules. Copy: `components/schedule-state.client.test.tsx:181`.
- `components/secret-request-card.client.test.tsx:13-57` DL 38 M. CSS hook plus jsdom global setup repeated from the sibling client tests. Copy: `components/tool-call-row.client.test.tsx:15`.
- `components/secret-request-card.render.test.ts:1-26` DL 20 L. Copied jiti spawn runner; only the path and title differ. Copy: `components/schedules.render.test.ts:1`.
- `components/setup-card.client.test.tsx:15-49` DL 31 M. Same setup shape and matchMedia stub. It adds storage and CustomEvent, and leaves out keyboard, button and animation-frame globals. Copy: `components/tool-call-row.client.test.tsx:22`.
- `components/setup-card.render.test.ts:1-26` DL 20 L. Copied jiti spawn runner; only the path and title differ. Copy: `components/schedules.render.test.ts:1`.
- `components/todo-progress-panel.client.test.tsx:14-46` DL 29 L. Same setup as tool-call-row with fewer event globals; same matchMedia and timer-based frames. Copy: `components/tool-call-row.client.test.tsx:22`.
- `components/todo-progress-panel.render.test.ts:1-26` DL 20 L. Copied jiti spawn runner; only the path and title differ. Copy: `components/schedules.render.test.ts:1`.
- `components/tool-call-row.client.test.tsx:14-57` DL 37 M. CSS hook plus jsdom global setup repeated from the sibling client tests. Copy: `components/schedules.client.test.tsx:19`.
- `components/tool-call-row.render.test.ts:1-26` DL 20 L. Copied jiti spawn runner; only the path and title differ. Copy: `components/schedules.render.test.ts:1`.
- `components/tool-result-cards.render.test.ts:1-24` DL 18 M. Boilerplate file that spawns jiti on one .tsx test and checks the exit status. Copy: `components/typed-names.render.test.ts:1`.
- `components/typed-names.client.test.tsx:28-71` DL 40 L. Composer DOM setup is identical to rewind: globals, matchMedia, BroadcastChannel, scroll stub and empty rect. Copy: `components/rewind.client.test.tsx:26`.
- `components/typed-names.render.test.ts:1-25` DL 19 M. Same jiti spawn boilerplate; only the title and the file path differ. Copy: `components/workspace-chip.render.test.ts:1`.
- `components/workspace-changes-card.client.test.tsx:24-74` DL 48 L. 51-line DOM setup is identical to pull-request-follow-ups, comments included. Copy: `components/pull-request-follow-ups.client.test.tsx:15`.
- `components/workspace-changes-card.render.test.ts:1-27` DL 20 M. Same jiti spawn boilerplate; only the title, path and timeout differ. Copy: `components/workspace-chip.render.test.ts:1`.
- `components/workspace-chip.client.test.tsx:16-72` DL 50 M. The CSS import hook, the jsdom globals, the ResizeObserver and matchMedia stubs, and the catalog setup. Copy: `components/workspace-changes-card.client.test.tsx:16`.
- `hooks/use-chat-media.client.test.tsx:115-438` DL 85 L. Eight tests each declare the same latest/keep/Harness block and mount it by hand. Several also stub URL.revokeObjectURL by hand. Copy: `hooks/use-chat-media.client.test.tsx:441`.
- `hooks/use-chat-media.render.test.ts:1-26` DL 20 M. Same jiti spawn boilerplate; only the title and the file path differ. Copy: `components/workspace-chip.render.test.ts:1`.
- `hooks/use-composer-drafts.client.test.tsx:20-55` DL 30 L. Same composer DOM setup as rewind, without DOMRect, the global matchMedia, customElements and the BroadcastChannel override. Copy: `components/rewind.client.test.tsx:26`.
- `hooks/use-composer-drafts.client.test.tsx:223-514` DL 10 L. 223-228 writes out the storage dump that stored() (303) gives. The now() snapshot at 468 is written again at 510. Copy: `hooks/use-composer-drafts.client.test.tsx:303`.
- `hooks/use-composer-drafts.client.test.tsx:827-848` DL 13 L. The midTurn stub with a deferred edit, and the lookup of the Edit button, repeat the block at 274-290. Copy: `hooks/use-composer-drafts.client.test.tsx:274`.
- `hooks/use-conversation-store.test.ts:33-498` DL 105 L. The first tests each write out the JSDOM globals, a Probe component, createRoot and often a seven-field row factory. Copy: `hooks/use-conversation-store.test.ts:501`.
- `hooks/use-conversation-store.test.ts:123-152` DL 18 L. The JSDOM globals, row builder, Probe component and titles helper repeat the previous test. Copy: `hooks/use-conversation-store.test.ts:67`.
- `hooks/use-conversation-store.ts:324-393` DL 18 M. togglePin, setWorkspace and setEnvironment each repeat the same flow: find the row, edit it, patch, then apply and announce, or restore the field. Copy: `hooks/use-conversation-store.ts:375`.
- `hooks/use-draft-tags.ts:1-64` DC 64 M. The whole file holds useDraftTags, which only two test harnesses import.
- `hooks/use-generalist-agent-compact.test.ts:8-83` DL 35 M. The module stubs and the registerHooks resolver are almost the same as those in use-generalist-agent.test.ts and deleted-chat.test.ts. Copy: `hooks/use-generalist-agent.test.ts:16`.
- `hooks/use-generalist-agent-compact.test.ts:407-421` RT 15 L. "a stop during /compact drops the hidden send" is a subset of the later test "a stop drops the held hidden send". Copy: `hooks/use-generalist-agent-compact.test.ts:524`.
- `hooks/use-generalist-agent-compact.test.ts:451-559` DL 17 L. An inline onDone and close block (451-459) and a local finish helper (550-559) both repeat finishCall. Copy: `hooks/use-generalist-agent-compact.test.ts:587`.
- `hooks/use-generalist-agent-compact.test.ts:827-879` RT 33 L. "after a /compact, the next context report shows" repeats the full setup and the null assertion of the test at 742. Copy: `hooks/use-generalist-agent-compact.test.ts:742`.
- `hooks/use-generalist-agent.test.ts:1220-1236` DL 12 L. The wizard override test builds its own JSDOM, globals, Probe, root and act instead of using mount(). Copy: `hooks/use-generalist-agent.test.ts:124`.
- `hooks/use-generalist-agent.test.ts:1846-1871` DL 13 L. The failed-answer-after-Stop test hand-builds the input gate, the outcome global and their cleanup. Copy: `hooks/use-generalist-agent.test.ts:1874`.
- `hooks/use-generalist-agent.ts:848-883` OA 32 L. callbacksRef lists the same seven callbacks four times: in the type, the initial value, the effect body and the effect deps.
- `hooks/use-generalist-agent.ts:973-1058` DL 16 L. appendReply, pushToolCall, patchThinking and finishToolCall each hand-write the 'last assistant message, slice, replace last' update. Copy: `hooks/use-generalist-agent.ts:1232`.
- `hooks/use-generalist-agent.ts:1061-1129` DL 17 L. appendToolOutput, appendTranscript and appendToolContent repeat the same block: take the last assistant message, map to the running call by id, track `changed`, copy the array. Copy: `hooks/use-generalist-agent.ts:1085`.
- `hooks/use-seen-on-leave.test.ts:22-212` DL 16 L. The same six-line JSDOM and globalThis setup is copied into four tests and followProbe in this file. Copy: `hooks/use-seen-on-leave.test.ts:22`.
- `hooks/use-wizard-state.tsx:470-557` DC 44 L. The overridden-field tracking: agentWrittenRef and every setOverridden branch in setField, applyAgentPatch, clearField and reset, plus the overriddenFields memo.
- `hooks/wizard-nav.render.test.ts:1-26` DL 15 L. Copied jiti spawn wrapper: same spawnSync call, environment, alias and status assertion, with only the file name different. Copy: `frontend/src/features/connectors/components/connectors-tab.render.test.ts:10`.
- `lib/chat-media.render.test.ts:1-26` DL 15 L. Copied jiti spawn wrapper, identical to wizard-nav.render.test.ts except the test name and the file. Copy: `hooks/wizard-nav.render.test.ts:11`.
- `lib/cli-commands.client.test.tsx:19-60` DL 35 L. Same composer DOM setup as rewind, but it does not unset BroadcastChannel. The block also matches composer-slash line for line. Copy: `components/rewind.client.test.tsx:26`.
- `lib/cli-commands.render.test.ts:1-25` DL 14 L. Copied jiti spawn wrapper, identical to the other render tests except the test name and the file. Copy: `hooks/wizard-nav.render.test.ts:11`.
- `lib/fork.test.ts:7-18` DL 11 L. The registerHooks resolver for '@/' and './' imports is a copy of the one in composer-drafts.test.ts. Copy: `lib/composer-drafts.test.ts:9`.
- `lib/screen-agent.test.ts:43-201` DL 30 L. Eight tests rebuild the same navigator stub (screen, forward, goToScreen, goForwardTo pushing to calls). Copy: `lib/screen-agent.test.ts:58`.
- `lib/screen-agent.test.ts:111-123` RT 13 L. Test 'every continue names the next screen, and a plain next move runs Continue'. Copy: `lib/screen-agent.test.ts:125`.
- `lib/setup-chat-wiring.test.ts:1003-1014` DL 11 L. screenEffect repeats the createSourceFile, visit, find React.useEffect and assert sequence. Copy: `lib/setup-chat-wiring.test.ts:1472`.
- `lib/setup-chat-wiring.test.ts:1054-1065` DL 11 L. The leave-/submit test repeats the effect lookup and transpile, selecting by dependency list instead of body text. Copy: `lib/setup-chat-wiring.test.ts:1472`.
- `lib/setup-chat-wiring.test.ts:1645-1668` DL 18 L. Parses a file, finds a useEffect by marker text and transpiles its callback by hand. Copy: `lib/setup-chat-wiring.test.ts:1472`.
- `lib/tool-meta.ts:120-568` DC 76 L. Every TOOL_META entry carries a `description` thunk (often 2-4 lines), resolved by resolveMeta into ToolMeta.description.
- `lib/tool-results.test.ts:324-334` TF 11 L. Two tests (300-310 and 324-334) prove that retired error keys in a stored workspace save show no error card.
- `lib/tool-results.test.ts:748-757` RT 10 L. Test 'open_repo's reasons arrive as errors' loops repoTree/numberedFile over {error: reason} strings. Copy: `lib/tool-results.test.ts:690`.
- Small: `components/ApprovalShell.tsx` 14-54 OA 8; `components/Carousel.tsx` 121-129 DC 9; `components/ChatContextUsage.tsx` 90-96 DL 6; `components/ComputerUse.tsx` 96-210 DC 7; `components/ConversationDrawer.tsx` 532-540 DC 9 M; `components/DatasetUploadCard.tsx` 37-38 NW 2; `components/EntryRow.tsx` 140-150 DC 2; `components/GeneralistPanel.tsx` 418-429 IC 1, 433-454 DC 6, 1086-1090 NL 5, 2712-2739 DL 5; `components/MinimizedPill.tsx` 5-59 DC 8; `components/NativeToolBody.tsx` 183-189 DL 7; `components/PresenceStrip.tsx` 7-27 DC 2; `components/ProposedPlanCard.tsx` 31-38 DL 7; `components/SearchResultsCard.tsx` 137-144 DL 7; `components/SubmitSummaryCard.tsx` 30-39 NL 3; `components/ToolCallRow.tsx` 509-531 DL 8; `components/TurnCheckCard.tsx` 69-76 DL 8; `components/WizardWriteCard.tsx` 73-75 DL 3; `components/approval-choices.client.test.tsx` 459-459 TF 1, 567-572 RT 6; `components/cli-turn-parts.client.test.tsx` 75-84 DL 9; `components/code-run-row.client.test.tsx` 67-76 DL 9; `components/result-card-atoms.tsx` 21-24 OT 2, 71-75 NW 5; `components/schedules.client.test.tsx` 573-576 RT 4; `components/setup-card.client.test.tsx` 15-49 DL 4; `components/todo-progress-panel.client.test.tsx` 14-46 DL 4; `components/tool-renderers.tsx` 326-333 NL 6, 480-488 NL 5, 519-522 IC 3; `components/tool-result-cards.test.tsx` 286-296 DL 6; `components/workspace-changes-card.client.test.tsx` 239-247 DL 7; `hooks/use-chat-media.tsx` 503-527 DL 8; `hooks/use-conversation-store.ts` 472-473 NW 2; `hooks/use-generalist-agent.test.ts` 2138-2165 DL 7, 4018-4027 RT 9; `hooks/use-generalist-agent.ts` 331-334 DC 4, 1131-1137 NW 7, 1983-1987 DL 3, 2295-2302 OT 4, 2646-2654 OT 6; `hooks/use-wizard-state.tsx` 27-32 DC 6; `index.ts` 2-25 DC 4; `lib/approval-events.test.ts` 80-83 TF 3; `lib/ask-user.ts` 38-39 DC 2; `lib/background-end.ts` 53-61 DL 3; `lib/chat-media.ts` 116-127 DL 8; `lib/conversation-api.ts` 331-337 DL 4, 405-426 DL 6; `lib/edit-turn.ts` 51-53 IC 2; `lib/feature-flag.ts` 1-2 NW 2; `lib/model-changes.test.ts` 43-45 RT 3; `lib/screen-agent.ts` 137-139 DL 2; `lib/settings-actions.ts` 34-44 DL 9; `lib/stored-model-tags.ts` 31-34 DL 3; `lib/stream-events.test.ts` 136-139 RT 4, 198-203 RT 6; `lib/stream-events.ts` 362-365 DC 4; `lib/stream.test.ts` 298-324 DL 7; `lib/subagent-calls.ts` 4-6 NL 2; `lib/tool-meta.test.ts` 79-91 RT 9; `lib/tool-meta.ts` 555-560 CR 3, 605-626 DL 3, 729-740 DC 3; `lib/turn-edits.ts` 28-30 DL 3; `lib/types.ts` 79-82 NL 4; `lib/wallet-view.test.ts` 7-35 TF 4

### `frontend/src/features/artifacts` (570 lines)

- `components/JobsTab.tsx:483-500` DL 15 L. useNow(ticking) is a private one-second clock hook; the subagents tab has its own useNow(running). Copy: `tabs/subagents-tab.tsx:271`.
- `components/artifact-pane.render.test.ts:6-26` DL 16 L. The jiti spawn wrapper is copied in full; only the test file name differs. The same jiti spawn path appears in about 150 test files. Copy: `components/jobs-tab.render.test.ts:7`.
- `components/artifact-pane.test.tsx:342-402` DL 18 L. Two tests define their own tile pick and + button lookups. Copy: `components/artifact-pane.test.tsx:230`.
- `components/artifact-pane.test.tsx:523-1459` DL 15 L. Eight reducer tests each define a local draft() builder that returns the same draft action with small field changes. Copy: `components/artifact-pane.test.tsx:551`.
- `components/artifact-pane.test.tsx:891-1939` DL 35 L. Seven or so tests write the same respond stub: /versions gives a list, any other URL gives one artifact JSON. Copy: `components/artifact-pane.test.tsx:1037`.
- `components/artifact-pane.test.tsx:913-925` RT 13 L. The test that a cleared placeholder takes its draft tab away repeats the earlier placeholder-row-goes test, without the streamed text. Copy: `components/artifact-pane.test.tsx:720`.
- `components/artifact-pane.test.tsx:1737-2032` DL 38 L. About ten tests each repeat the srcdoc token regex and an act() block that dispatches a MessageEvent from the iframe. Copy: `components/artifact-pane.test.tsx:1069`.
- `components/hardening-verdict-bar.render.test.ts:6-26` DL 16 L. Same copied jiti spawn wrapper, with one different file name. Copy: `components/artifact-pane.render.test.ts:6`.
- `components/jobs-tab.client.test.tsx:24-68` DL 25 M. The jsdom global setup (window, observers, matchMedia stub, ResizeObserver stub, animation frame) repeats the setup of the artifact pane test. Copy: `components/artifact-pane.test.tsx:16`.
- `components/library-and-share.render.test.ts:1-26` DL 18 L. Boilerplate file that spawns jiti to run one .tsx test. Copy: `kit/schema.test.ts:138`.
- `hooks/use-artifact-jobs.ts:84-114` OA 12 L. taskItems merges jobs and runs into one list, and filterTasks then splits them by kind again.
- `hooks/use-artifact-jobs.ts:101-114` OA 13 L. filterTasks splits a list that JobsTab has just mixed with taskItems(jobs, runs).
- `kit/ComponentView.tsx:124-146` DL 18 L. askForDataset repeats the ArtifactFrame function: the same owner filter, question, choices and bind call. The only difference is an onBound callback. Copy: `components/ArtifactFrame.tsx:60`.
- `kit/ComponentView.tsx:623-665` DL 12 L. The failed-rows and gone-rows notices write out the same alert markup that RowNotice already draws. Copy: `kit/ComponentView.tsx:699`.
- `kit/LabelControls.tsx:305-331` DL 12 L. Two identical Button blocks for Dismiss and Retry in the save-error branch. Copy: `kit/LabelControls.tsx:319`.
- `kit/component-view.test.tsx:770-781` RT 11 L. 'keep my value writes over the other change only on the user's choice' repeats the earlier conflict test. Copy: `kit/component-view.test.tsx:213`.
- `kit/use-dataset-rows.ts:23-551` DC 13 M. The onData listener for ARTIFACT_DATA_EVENT (constant and doc at lines 23-28) has no producer. Only component-view.test.tsx dispatches the event.
- `lib/bridge-host.ts:453-466` DL 13 L. paramsOf, cents and estimateOf are written again, with the same code, in ComponentView.tsx. Copy: `kit/ComponentView.tsx:148`.
- `tabs/browser-tab.render.test.ts:1-26` DL 19 L. Boilerplate that spawns jiti for one client test file. Only the test name and the path differ. Copy: `tabs/subagents-tab.render.test.ts:1`.
- `tabs/registry.ts:18-45` DL 13 L. The TabKind union and the TAB_KINDS array list the same twelve strings by hand. Copy: `tabs/registry.ts:32`.
- `tabs/registry.ts:379-394` OA 16 L. selectTab builds a new state, but its one caller only reads whether the selection was accepted.
- `tabs/subagents-tab.client.test.tsx:19-76` DL 42 M. The jsdom harness (CSS hook, timers, globals, observer stubs, matchMedia, navigator) is copied into each client test. Copy: `tabs/browser-tab.client.test.tsx:19`.
- `tabs/subagents-tab.client.test.tsx:27-76` DL 16 M. Timer redirect to the mock clock, matchMedia stub and globals repeat. Differences: IntersectionObserver, cancelAnimationFrame and navigator here; jobs-tab installs fetch in the block. Copy: `components/jobs-tab.client.test.tsx:24`.
- `tabs/subagents-tab.render.test.ts:1-26` DL 19 L. The same jiti spawn boilerplate, copied for the subagents client test. Copy: `frontend/src/shared/ui/xterm-view.render.test.ts:11`.
- `tabs/terminal-tab.render.test.ts:1-26` DL 18 L. Same copied jiti spawnSync runner, already drifted: it adds a timeout and omits the NODE_TEST_CONTEXT reset. Copy: `frontend/src/features/billing/components/embedded-checkout.render.test.ts:1`.
- Small: `components/ArtifactFrame.tsx` 34-38 DL 4, 382-388 DL 4; `components/HardeningVerdictBar.tsx` 126-126 DC 1; `components/JobsTab.tsx` 384-416 IC 5 M; `components/LibraryList.tsx` 23-25 NW 3; `components/PaneHost.tsx` 112-120 DL 7, 313-320 DL 6, 760-798 DL 4 M; `components/artifact-pane.test.tsx` 1049-1092 OT 2; `hooks/use-artifact-jobs.ts` 38-41 NW 4; `hooks/use-artifacts.ts` 490-549 OA 6; `kit/component-view.test.tsx` 1533-1541 RT 9; `lib/bridge-host.test.ts` 1328-1332 RT 5; `lib/bridge-host.ts` 144-154 DL 7, 385-389 DL 3; `lib/bridge-protocol.ts` 442-459 OA 6; `tabs/browser-state.ts` 114-120 NW 7; `tabs/browser-tab.client.test.tsx` 289-296 DL 7; `tabs/browser-tab.tsx` 467-474 OA 4; `tabs/subagents-tab.tsx` 40-44 NW 4, 133-163 DL 6, 233-236 DL 2, 482-491 DL 8

### `frontend/src/features/auth` (30 lines)

- `components/LoginView.tsx:501-771` DL 30 L. The animated error paragraph (AnimatePresence, motion.p, role=alert) is written four times. Copy: `components/LoginView.tsx:576`.

### `frontend/src/features/billing` (116 lines)

- `components/UsageTab.tsx:31-45` DL 14 L. timeZone() and localDay() re-implement existing helpers. Copy: `frontend/src/shared/lib/schedule-rule.ts:294`.
- `components/embedded-checkout.client.test.tsx:79-108` DL 14 L. The title and Escape test hand-writes container, root, render and cleanup. Copy: `components/embedded-checkout.client.test.tsx:111`.
- `components/embedded-checkout.render.test.ts:1-26` DL 18 L. Boilerplate jiti spawnSync runner, identical except for the test path and title. Copy: `components/wallet-tab-local-buy.render.test.ts:1`.
- `components/wallet-tab-local-buy.client.test.tsx:316-330` RT 13 L. The 404 test repeats the 503 test at line 300 line for line. Copy: `components/wallet-tab-local-buy.client.test.tsx:300`.
- `lib/wallet.ts:46-65` DC 20 M. PricingTerms and DEFAULT_PRICING_TERMS (usageMarkup, byokFeeFraction), plus WalletBalance.pricing.
- `providers/byok-provider.tsx:159-189` DL 14 L. The mount effect repeats the fetch, stale-generation check, setKeys, setOpenrouterOAuthAvailable and setFailed logic of reload. Copy: `providers/byok-provider.tsx:137`.
- Small: `lib/hosted-balance.ts` 23-25 OA 3; `lib/wallet.test.ts` 32-35 TF 4, 54-57 RT 4, 54-58 RT 1; `lib/wallet.ts` 21-22 DL 2, 122-125 DC 4, 122-126 DC 1; `providers/byok-provider.tsx` 80-84 OA 4

### `frontend/src/features/blog` (131 lines)

- `components/blog-figures.css:430-439` DC 10 L. Rules for .plot .lbtn > rect in the base, hover and on states.
- `components/blog-figures.css:587-653` DC 67 L. Rules for .nv-row, .nv-k, .kl, .kv, .meter, .hi and .lo.
- `components/blog-figures.css:819-844` DC 26 L. The .bf-tip pointer tooltip styles.
- `components/blog-figures.tsx:67-77` DC 11 L. placeAtPointer places the pointer tooltip.
- `components/blog-figures.tsx:134-150` DC 17 L. The current, hideTip and onPointer logic of the [data-tt] tooltip.

### `frontend/src/features/connectors` (250 lines)

- `components/DatasetCredentialForm.tsx:41-60` DC 20 L. Textarea branch for multiline credential fields.
- `components/connectors-tab.client.test.tsx:13-62` DL 34 M. Another copy of the JSDOM global setup and matchMedia stub. Copy: `components/mcp-connections-list.client.test.tsx:22`.
- `components/local-mcp-servers.client.test.tsx:12-76` DL 48 L. JSDOM global setup (globals, matchMedia, observers, navigator) copied almost line for line. Copy: `components/mcp-connections-list.client.test.tsx:22`.
- `components/local-mcp-servers.client.test.tsx:650-665` RT 16 L. 'a sign-in that runs at mount is followed until it ends' repeats the poll test with one poll in place of three. Copy: `components/local-mcp-servers.client.test.tsx:392`.
- `components/mcp-connections-list.client.test.tsx:243-290` DL 26 L. flush, mount, byLabel, buttonByText, click and type repeat. Differences: mount takes focusProvider here and local there; buttonByText lacks the scope argument. Copy: `components/local-mcp-servers.client.test.tsx:166`.
- `components/providers.tsx:170-188` DC 17 M. The github and gitlab cases of providerMeta.
- `components/saved-secrets-section.render.test.ts:10-31` DL 17 L. Spawns a jiti child with the same env, alias and status assertion as runClientTest; only one extra stylesheet alias differs. Copy: `components/connectors-tab.render.test.ts:10`.
- `hooks/use-connectors.ts:165-190` DL 15 L. useMcpConnections repeats the state, nonce, refetch and cancellable load effect of useConnectors line for line. Copy: `hooks/use-connectors.ts:47`.
- Small: `components/ConnectorImportDialog.tsx` 103-109 DL 7; `components/LocalMcpServers.tsx` 48-56 DL 9; `components/McpConnectionsList.tsx` 228-239 OA 5; `components/SavedSecretsSection.tsx` 169-177 DL 5; `components/local-mcp-servers.client.test.tsx` 71-74 OT 4, 480-485 DL 5; `components/mcp-connections-list.client.test.tsx` 482-488 DL 6, 2375-2377 DL 2; `components/providers.tsx` 68-69 NW 2; `components/saved-secrets-section.client.test.tsx` 67-74 DL 7; `hooks/use-connectors.ts` 80-88 DL 5

### `frontend/src/features/dashboard` (182 lines)

- `components/AnalyticsCharts.tsx:327-346` DL 14 L. DailyLines repeats the grid, XAxis and YAxis configuration of StackedTimeline; only the Y label differs. Copy: `components/AnalyticsCharts.tsx:227`.
- `components/AnalyticsEmpty.tsx:14-73` DC 22 L. The loading-error variant, its onRetry prop and the action config type that only it uses.
- `components/AnalyticsTabSkeleton.tsx:176-259` OT 18 L. Bare div wrappers with no class or props surround the whole body and every section.
- `components/JobsTab.tsx:302-424` DL 55 L. Eight ColumnHeader blocks repeat the same currentSort, sortDir, onSort, filters, onFilter, openFilter, width, onResize and collapse props. Copy: `components/AnalyticsTables.tsx:87`.
- `components/UsageCharts.tsx:29-42` DL 10 L. accessLabel maps mine/owner/editor/viewer to the same messages as inline maps in AnalyticsFilterChips and DashboardView. Copy: `components/AnalyticsFilterChips.tsx:65`.
- `lib/status-badges.render.test.ts:1-24` DL 15 L. Third copy of the jiti spawn launcher, already drifted: no timeout and no NODE_TEST_CONTEXT reset. Copy: `frontend/src/features/docs/components/docs-markdown.render.test.ts:1`.
- Small: `components/AdminDashboard.tsx` 16-16 DC 1; `components/AnalyticsTables.tsx` 27-30 DL 4; `components/BulkActionBar.tsx` 25-157 OA 5; `components/DashboardView.tsx` 460-487 DL 6; `components/UsageCharts.tsx` 3-186 DC 9; `constants.ts` 1-13 NW 3; `hooks/use-dashboard-analytics.ts` 27-137 DC 2; `hooks/use-queue-status.ts` 19-25 DL 3; `lib/admin-dashboard.ts` 45-52 DL 7; `lib/jobs-columns.test.ts` 16-19 TF 4; `lib/status-badges.tsx` 44-46 IC 2; `lib/transform-chart-data.ts` 55-134 DC 2

### `frontend/src/features/datasets` (42 lines)

- `components/DatasetPickerDialog.tsx:132-150` DL 16 L. The dataset meta line (rows, columns, size, updated, with dot separators) is written out again, identical to DatasetCard. Copy: `components/DatasetCard.tsx:169`.
- Small: `components/DatasetEditorView.tsx` 77-82 DL 5; `components/DatasetPreviewPanel.tsx` 101-101 OT 1; `components/DatasetRowsView.tsx` 42-217 DC 8; `components/dataset-cells.ts` 15-25 DL 8; `hooks/use-datasets.ts` 7-60 DC 4

### `frontend/src/features/docs` (101 lines)

- `components/docs-agent-panel.client.test.tsx:13-57` DL 31 L. Same composer DOM setup as rewind; it only adds sessionStorage. Copy: `frontend/src/features/agent-panel/components/rewind.client.test.tsx:26`.
- `components/docs-agent-panel.render.test.ts:1-27` DL 18 L. Copy-pasted jiti launcher (frontend path, spawnSync, env, alias, assertion); only the target file and test name differ. Copy: `components/docs-markdown.render.test.ts:1`.
- `lib/chrome.ts:19-761` DC 36 L. Chrome strings searchEmpty and apiReference exist in the interface and in all 17 locale objects.
- `lib/docs-queue.test.ts:26-36` RT 11 L. "docs Enter and Tab queue without a steering channel" exercises only shared SteerQueue and midTurnKeyAction.
- Small: `components/docs-agent-panel.tsx` 57-61 DC 1; `components/docs-toc.tsx` 7-11 DL 4

### `frontend/src/features/downloads` (47 lines)

- `components/downloads-page.client.test.tsx:7-43` DL 22 L. Same globals, observer and catalog as shell-nav-controls. Differences: the /download URL and a matchMedia stub. Copy: `frontend/src/shared/layout/shell-nav-controls.client.test.tsx:11`.
- `components/downloads-page.render.test.ts:11-25` DL 12 L. Hand-written spawnSync jiti harness for running a .tsx test suite. Copy: `frontend/src/shared/ui/settings-row.render.test.ts:10`.
- `lib/download-platforms.test.ts:7-17` RT 11 L. Test restates the one-line URL template for both architectures.
- Small: `components/downloads-page.test.tsx` 165-169 TF 2

### `frontend/src/features/experience` (202 lines)

- `components/ExperienceLevelControl.tsx:29-81` IC 10 L. Private ExperienceLevelSwitch reads the context again and has its own null guard; its doc comment repeats the parent's.
- `components/IntakeHost.tsx:80-101` DL 14 L. PRIVACY_OPTIONS repeats the policy to label and description key map that Settings already holds. Copy: `frontend/src/features/settings/components/PrivacyTab.tsx:77`.
- `components/SpotlightMask.tsx:14-138` DC 16 L. Transition dim overlay shows only when isTransitioning is true. Neither caller passes isTransitioning, padding or borderRadius.
- `lib/intake-interview.test.ts:68-81` DC 14 L. Test pins profileSoFar's interviewer vocabulary, such as `no_training`.
- `lib/intake.ts:25-92` DC 24 L. byok_provider, level_chosen and spending_limit_cents (plus DEFAULT_SPENDING_LIMIT_CENTS and its comment) are never set to a real value by the setup.
- `lib/intake.ts:109-324` CR 12 L. Four three-line section banners: interview agenda, interviewer's profile, resumable draft, language switch.
- `lib/intake.ts:153-284` DC 44 L. Draft fields turns, options and fixed, with perPhase, parseTurns and parseOptions, are stored and parsed but never read by any component.
- `lib/intake.ts:164-189` DC 26 L. profileSoFar builds the interviewer's profile; its only production output is IntakeResume.profile, from which only `language` is read back.
- Small: `components/GuidedChoiceLine.tsx` 5-41 OA 7; `lib/abstraction.ts` 76-83 IC 5; `lib/cli-connect.test.ts` 26-29 RT 4; `lib/intake-interview.test.ts` 6-15 DL 9; `lib/intake.ts` 315-316 NL 2; `lib/setup-tour.test.ts` 162-166 RT 5; `lib/setup-tour.ts` 211-217 NW 4; `providers/experience-provider.tsx` 24-113 DC 6

### `frontend/src/features/explore` (28 lines)

- Small: `hooks/use-popular-queries.ts` 7-10 OT 2; `hooks/use-public-dashboard.ts` 47-73 IC 5; `hooks/use-semantic-search.ts` 207-241 DC 8; `lib/date-range.ts` 15-20 DL 5; `lib/format.ts` 20-28 DL 8

### `frontend/src/features/landing` (13 lines)

- `components/landing-bits.tsx:41-54` DL 13 L. A local useReducedMotion hook, although the effort slider already has a private hook for the same media query. Copy: `frontend/src/shared/ui/agent/effort-slider.tsx:96`.

### `frontend/src/features/legal` (32 lines)

- `legal-dialog.client.test.tsx:8-37` DL 17 L. The same jsdom global setup is written again for the legal dialog test. Copy: `frontend/src/features/local-runtime/components/provider-setup.client.test.tsx:12`.
- `legal-dialog.render.test.ts:8-26` DL 14 L. Same jiti spawn wrapper for the legal dialog client test. Copy: `frontend/src/features/local-runtime/components/cli-accounts.render.test.ts:9`.
- Small: `legal-config.ts` 13-13 DC 1

### `frontend/src/features/local-runtime` (236 lines)

- `components/local-runtime.render.test.ts:7-24` DL 13 L. Same jiti spawn wrapper, without the timeout and the NODE_TEST_CONTEXT reset that its siblings have. Copy: `components/cli-accounts.render.test.ts:9`.
- `components/local-runtime.test.tsx:29-41` TF 13 L. The "proposer subscription menu" test renders no menu. It only reads two keys from he.json and en.json and checks that they exist and differ.
- `components/provider-setup.client.test.tsx:12-56` DL 42 L. DOM setup, matchMedia, catalog and local app env are identical to cli-accounts. Copy: `components/cli-accounts.client.test.tsx:13`.
- `components/provider-setup.render.test.ts:7-25` DL 14 L. Same jiti spawn wrapper, without the hang timeout that its sibling has. Copy: `components/cli-accounts.render.test.ts:9`.
- `hooks/use-cli-accounts.client.test.tsx:12-59` DL 40 M. Same setup as cli-accounts. Difference on purpose: a fast getComputedStyle stub, which must stay. Copy: `components/cli-accounts.client.test.tsx:13`.
- `hooks/use-cli-accounts.render.test.ts:7-27` DL 15 L. The spawnSync jiti wrapper with JITI_JSX, JITI_ALIAS and a status assert is a copy. Only the test path and title differ. Copy: `components/cli-accounts.render.test.ts:9`.
- `lib/add-provider.ts:61-87` OA 20 M. resolveWizardNavigation is a generic clamp-and-prerequisite navigator with a tagged union for a fixed two-step wizard.
- `lib/local-models.test.ts:190-202` RT 13 L. The Antigravity-only subscriptionProposer test repeats the pick and drop checks. Copy: `lib/local-models.test.ts:218`.
- `lib/local-models.test.ts:415-424` TF 10 L. The test reads en.json and asserts that two removed label keys are undefined and one label has a fixed text.
- Small: `components/ProviderSetup.tsx` 144-280 OA 4; `components/cli-accounts.client.test.tsx` 389-408 DL 4; `components/provider-setup.client.test.tsx` 269-274 DL 4; `hooks/use-cli-accounts.client.test.tsx` 12-59 DL 8, 708-714 RT 7; `hooks/use-local-models.ts` 413-413 DC 1, 574-580 DC 7; `lib/add-provider.test.ts` 37-40 TF 4; `lib/add-provider.ts` 48-51 OA 2; `lib/local-models.test.ts` 89-97 RT 9, 385-390 TF 6

### `frontend/src/features/local-usage` (143 lines)

- `components/LocalCliUsagePanel.tsx:366-443` DL 35 M. useCliAccess keeps local busy, ownSignOutFailed, shown and liveShown state beside the shared logout store. Copy: `components/LocalCliUsagePanel.tsx:1101`.
- `components/LocalCliUsagePanel.tsx:412-423` OA 12 M. The `connect` = false branch shows a terminal reconnect command.
- `components/cli-terminal.test.tsx:766-775` RT 10 L. "fails a sign-in whose time runs out, then goes on to the next CLI" repeats an earlier test. Copy: `components/cli-terminal.test.tsx:750`.
- `components/local-usage.test.tsx:818-847` RT 29 L. "drops a report of another period when the new period fails" is a weaker form of the next test. Copy: `components/local-usage.test.tsx:849`.
- `components/local-usage.test.tsx:1024-1065` DL 18 M. The useLocalCliUsage test sets up jsdom globals by hand instead of using the file's inDom helper. Copy: `components/local-usage.test.tsx:726`.
- `lib/usage-chart.ts:134-144` DC 11 L. areaPath and hoverIndex have no reference.
- Small: `hooks/use-cli-token-usage.ts` 28-35 DL 7; `hooks/use-local-cli-usage.ts` 113-120 DL 5, 405-405 OT 1; `lib/cli-usage.test.ts` 39-44 TF 6; `lib/cli-usage.ts` 15-16 DC 2; `lib/token-usage.ts` 268-274 DC 7

### `frontend/src/features/notifications` (13 lines)

- Small: `hooks/use-inbox.ts` 256-260 DL 4; `lib/catalog.test.ts` 158-161 TF 4, 176-180 RT 5

### `frontend/src/features/optimizations` (417 lines)

- `components/BestVersionTab.render.test.ts:1-24` DL 16 L. The jiti child-process launcher (path, env, alias, status assert) is copied in full; only the test name and target file differ. Copy: `components/BlackboxConfig.render.test.ts:1`.
- `components/BlackboxConfig.test.tsx:58-279` DL 20 L. The React.useState patch that starts SummaryTabs on another tab is written four times (lines 58, 99, 214, 256); only the tab id differs. Copy: `components/BlackboxConfig.test.tsx:99`.
- `components/ConfigCarousel.tsx:16-31` DL 16 L. SlideHeroCard renders the same SummaryRow with a bdi value as SlideMiniCard. Its required index prop is never read. Copy: `components/ConfigCarousel.tsx:33`.
- `components/ConfigTab.tsx:1-27` NW 22 L. ConfigTab only forwards job, source and payload.payload to BlackboxConfigCard.
- `components/ContinuousTab.render.test.ts:1-26` DL 18 L. Same jiti launcher boilerplate. Copy: `components/ConfigSummary.render.test.ts:1`.
- `components/LogsTab.tsx:377-487` DL 50 L. Seven ColumnHeader elements repeat the same sort, filter and resize props; only the column key, label and collapse value differ. Copy: `components/LogsTab.tsx:393`.
- `components/LogsTab.tsx:517-623` DL 44 L. The style block that sets width and maxWidth from logResize.widths[col] is written seven times, once for each column cell. Copy: `components/LogsTab.tsx:517`.
- `components/OptimizationDetailView.tsx:233-242` DL 10 L. parseTimestampMs, with its naive-ISO-as-UTC rule and comment, is written again here and in the dashboard's LiveElapsed. Copy: `frontend/src/features/dashboard/components/LiveElapsed.tsx:18`.
- `components/OptimizationDetailView.tsx:1189-1201` NL 13 L. tabs and phoneTabs counts are recorded beside tabIds in the same object.
- `components/OverviewTab.render.test.ts:14-33` DL 15 L. Another copy of the spawn-jiti test wrapper. Copy: `components/RunLifecycleNotice.render.test.ts:14`.
- `components/OverviewTab.test.tsx:192-202` TF 11 L. Tests that deleted files RunResultCard.tsx and HeldOutNotice.tsx do not exist and that the view source lacks those names.
- `components/RunLifecycleNotice.render.test.ts:1-31` DL 22 L. Spawn-jiti wrapper copied per .tsx test; only the test path and name change. Copy: `components/UsageTab.render.test.ts:1`.
- `components/ScheduledRunSetup.render.test.ts:1-24` DL 16 L. Another copy of the spawn-jiti test wrapper, without the CSS stub. Copy: `components/RunLifecycleNotice.render.test.ts:14`.
- `components/UsageTab.tsx:55-106` DC 26 L. Label maps and groupLabel branches for model, stage and candidate groupings; the tab hardcodes activeGrouping = "role" (line 424).
- `components/UsageTab.tsx:331-353` DC 22 L. Skeleton branches for notModelAt and grouping === "model"; the shape is always remembered with notModelAt -1 and grouping "role".
- `lib/blackbox-versions.ts:116-127` DL 10 L. The synthetic-key constant with single-key unwrapping, and a hand-written empty CandidateVersion literal. Copy: `frontend/src/features/trajectory/lib/types.ts:123`.
- Small: `components/BestVersionTab.tsx` 326-334 DL 7; `components/ConfigCarousel.tsx` 100-106 DC 7; `components/ConfigSummary.client.test.tsx` 143-175 OA 2; `components/OverviewTab.test.tsx` 53-58 TF 6; `components/OverviewTab.tsx` 124-161 OT 3; `components/PipelineStages.tsx` 49-53 DL 5; `components/RepoVersionBrowser.tsx` 218-226 DL 7; `components/ScheduledRunSetup.tsx` 29-163 OA 6; `components/UsageTab.test.tsx` 48-54 RT 7; `components/__fixtures__/overview.ts` 41-78 OA 6; `components/ui-primitives.tsx` 12-29 DC 5; `lib/blackbox-versions.ts` 18-19 DC 2; `lib/continuous.ts` 113-124 OA 8; `lib/detail-tabs.ts` 10-10 DC 1; `lib/run-kind-hint.test.ts` 31-35 NL 5; `lib/run-kind-hint.ts` 79-80 NL 2, 117-120 NW 4; `lib/run-usage.ts` 33-33 DC 1; `lib/stage-order.ts` 15-16 NL 2 M

### `frontend/src/features/settings` (719 lines)

- `components/AdminMetricsCard.tsx:75-151` DC 30 L. The non-compact variant of AdminMetricsView: the full TableIntro branch, the full header branch, the section class switch and the compact prop.
- `components/chat-tab.client.test.tsx:9-59` DL 47 L. Same DOM setup as theme-provider, plus localStorage and KeyboardEvent. The file keeps its own mutable env object. Copy: `frontend/src/shared/providers/theme-provider.client.test.tsx:8`.
- `components/chat-tab.render.test.ts:1-26` DL 21 L. jiti spawner boilerplate; only the test name and target path differ from its siblings. Copy: `components/mods-tab.render.test.ts:1`.
- `components/code-mode-setting.client.test.tsx:8-61` DL 50 L. Same DOM setup as theme-provider, with localStorage, KeyboardEvent, FocusEvent, NodeFilter and HTMLInputElement added. It sets no app env. Copy: `frontend/src/shared/providers/theme-provider.client.test.tsx:8`.
- `components/code-mode-setting.render.test.ts:1-26` DL 21 L. The same jiti spawner with another name and path. Copy: `components/chat-tab.render.test.ts:1`.
- `components/linked-macs.render.test.ts:1-24` DL 19 L. The same jiti spawner, but without the NODE_TEST_CONTEXT reset that most siblings have. Copy: `components/chat-tab.render.test.ts:1`.
- `components/mods-tab.client.test.tsx:8-60` DL 50 L. JSDOM, globals, ResizeObserver, matchMedia, catalog and app-env block is identical line for line to theme-provider. Copy: `frontend/src/shared/providers/theme-provider.client.test.tsx:8`.
- `components/notifications-tab.client.test.tsx:9-68` DL 56 L. Same DOM setup as theme-provider, plus five jsdom globals for the dialog focus trap. Copy: `frontend/src/shared/providers/theme-provider.client.test.tsx:8`.
- `components/notifications-tab.render.test.ts:1-26` DL 21 L. The same jiti spawner with another name and path. Copy: `components/chat-tab.render.test.ts:1`.
- `components/optimization-defaults.render.test.ts:1-24` RT 24 L. A jiti spawner whose only job is to run the absence-only optimization-defaults test. Copy: `components/linked-macs.render.test.ts:1`.
- `components/optimization-defaults.test.tsx:1-57` TF 57 L. The only test asserts that a removed setting's id and message key are absent from the HTML.
- `components/setup-billing-setting.client.test.tsx:8-61` DL 50 L. Same DOM setup and app env as theme-provider; only blank lines and formatting differ. Copy: `frontend/src/shared/providers/theme-provider.client.test.tsx:8`.
- `components/setup-billing-setting.render.test.ts:1-26` DL 21 L. The same jiti spawner with another name and path. Copy: `components/chat-tab.render.test.ts:1`.
- `components/skills-sync.client.test.tsx:8-62` DL 51 L. Same DOM setup as theme-provider. It only adds the HTMLInputElement and NodeFilter globals. Copy: `frontend/src/shared/providers/theme-provider.client.test.tsx:8`.
- `components/skills-sync.render.test.ts:1-26` DL 21 L. The same jiti spawner with another name and path. Copy: `components/chat-tab.render.test.ts:1`.
- `components/skills-tab.client.test.tsx:8-60` DL 49 L. Same 53-line DOM setup as theme-provider. Only difference: localMode is false. Copy: `frontend/src/shared/providers/theme-provider.client.test.tsx:8`.
- `components/skills-tab.render.test.ts:1-26` DL 21 L. The same jiti spawner with another name and path. Copy: `components/chat-tab.render.test.ts:1`.
- `hooks/use-settings-modal.client.test.tsx:10-46` DL 32 L. JSDOM setup plus the render helper with rerender and unmount are identical to loading.client.test.tsx, comment included. Copy: `frontend/src/shared/ui/loading.client.test.tsx:10`.
- `hooks/use-settings-modal.render.test.ts:1-26` DL 18 L. Boilerplate that spawns a jiti child to run a .client.test.tsx file. Copy: `hooks/use-user-prefs.render.test.ts:1`.
- `hooks/use-user-prefs.tsx:76-87` DC 12 L. resetAll in the prefs context, with its interface field and memo entries.
- Small: `components/NotificationsTab.tsx` 461-467 DL 5, 592-603 DL 8; `components/PrivacyTab.tsx` 74-77 NW 4; `components/SettingsModal.tsx` 1001-1003 OT 3; `components/SetupBillingSetting.tsx` 13-19 OA 4; `components/chat-tab.client.test.tsx` 9-59 DL 4; `components/code-mode-setting.client.test.tsx` 8-61 DL 4; `lib/prefs.test.ts` 59-65 TF 7; `lib/prefs.ts` 66-70 DL 2, 105-111 DC 7

### `frontend/src/features/sidebar` (122 lines)

- `components/Sidebar.tsx:764-841` OA 10 L. AnimatePresence mode="wait" initial={false} around one motion.div with the constant key "runs".
- `components/sidebar-chats.client.test.tsx:144-153` TF 10 L. Test asserts that the Chats view holds no New chat button and no new-chat nav row.
- `components/sidebar-chats.client.test.tsx:579-590` RT 12 L. Test that Group by Environment in the web app shows only the Cloud heading.
- `hooks/use-chats-on-expand.render.test.ts:1-27` DL 18 L. Same jiti spawn wrapper again, with only the file name and a timeout changed. Copy: `frontend/src/features/settings/hooks/use-settings-modal.render.test.ts:1`.
- `lib/chat-groups.ts:59-81` DL 18 L. applyGroupOrder is the same fresh-then-ranked ordering as applyChatOrder, keyed by `key` instead of `id`. Copy: `lib/chat-order.ts:17`.
- `lib/row-motion.ts:1-16` DL 14 L. ROW_EASE, ROW_MOTION and rowTransition repeat the dashboard table's definitions exactly. Copy: `frontend/src/features/dashboard/components/JobsTab.tsx:167`.
- Small: `components/Sidebar.tsx` 256-289 DC 4, 603-1179 DL 9, 618-627 DL 4, 1200-1202 DC 2; `components/WorkspaceGroupHeader.tsx` 270-274 DC 5; `components/sidebar-chats.client.test.tsx` 628-813 DL 6, 669-676 DL 5; `lib/group-jobs.ts` 15-16 DC 1; `lib/run-view.ts` 88-92 DL 4

### `frontend/src/features/submit` (1,780 lines)

- `agentic-ide/ReviewPane.client.test.tsx:13-81` DL 64 L. Page-error console, JSDOM, globals, wide ResizeObserver, scroll and Range stubs are identical to file-links. Copy: `agentic-ide/file-links.client.test.tsx:13`.
- `agentic-ide/ReviewPane.client.test.tsx:977-1017` DL 33 L. The unread-file tab test copies the failed-read test above: same repo stub, mount, first failure and retry asserts. Copy: `agentic-ide/ReviewPane.client.test.tsx:936`.
- `agentic-ide/ReviewPane.render.test.ts:1-34` DL 26 L. Hand-copied jiti spawnSync runner for one client test file. Copy: `frontend/src/features/sidebar/hooks/use-sidebar-collapsed.render.test.ts:8`.
- `agentic-ide/draft-changes.test.ts:31-53` DC 23 L. Tests of fileStats and draftRows line counts.
- `agentic-ide/draft-changes.test.ts:62-111` DC 50 L. Tests of the draftRows cache, unchanged-row numbering, replaceLine and fitDiffCache.
- `agentic-ide/draft-changes.ts:57-104` DC 48 L. DIFF_CACHE_SIZE, diffCache, fitDiffCache and draftRows: a numbered-row diff cache for the old Changes pane.
- `agentic-ide/draft-changes.ts:57-140` DC 36 L. The diff cache, fitDiffCache, draftRows and replaceLine have no production caller.
- `agentic-ide/draft-changes.ts:455-469` DC 15 L. fileStats counts added and removed lines of a draft file.
- `agentic-ide/file-links.render.test.ts:1-34` DL 26 L. The jiti spawn wrapper is identical to its sibling except for the test name and the client file path. Copy: `agentic-ide/ReviewPane.render.test.ts:1`.
- `agentic-ide/review/review-pane.client.test.tsx:13-76` DL 59 L. Same IDE setup as file-links; only comments are missing. Copy: `agentic-ide/file-links.client.test.tsx:13`.
- `agentic-ide/review/review-pane.client.test.tsx:94-107` DL 13 L. mount helper is identical to the one in ReviewPane.client.test.tsx. Copy: `agentic-ide/ReviewPane.client.test.tsx:129`.
- `agentic-ide/review/review-pane.render.test.ts:1-34` DL 26 L. Another copy of the jiti spawn wrapper; only the title, the relative depth and the client file path differ. Copy: `agentic-ide/ReviewPane.render.test.ts:1`.
- `components/ModelConfigModal.client.test.tsx:12-61` DL 44 L. Same matchMedia, ResizeObserver and globals in another order. It adds storage, focus and pointer globals, and unsets BroadcastChannel; no app env. Copy: `frontend/src/features/local-runtime/components/cli-accounts.client.test.tsx:13`.
- `components/ModelConfigModal.client.test.tsx:357-366` DL 10 L. An inline CatalogModel literal with the same fields and values as the KEY_MODEL constant. Copy: `components/ModelConfigModal.client.test.tsx:394`.
- `components/ModelConfigModal.render.test.ts:1-33` DL 25 L. A copied jiti spawn wrapper that runs one .tsx test file. Copy: `components/ReasoningEffortControl.render.test.ts:1`.
- `components/SlideToStart.tsx:18-83` DL 57 L. SPRING, SPARKS, rejumpSpark, STREAKS, Bolt and Streak are copies of the effort slider's definitions. Copy: `frontend/src/shared/ui/agent/effort-slider.tsx:20`.
- `components/TotalBudgetCard.render.test.ts:1-23` DL 17 L. A copied jiti spawn wrapper. Copy: `components/v2/BudgetSection.render.test.ts:1`.
- `components/blackbox/ShinkaSettingsPanel.render.test.ts:1-24` DL 18 L. A copied jiti spawn wrapper. Copy: `components/v2/BudgetSection.render.test.ts:1`.
- `components/blackbox/shared.tsx:16-50` DC 12 L. StepCard's description, tip and tutorial props, and the branches that render them.
- `components/blackbox/shared.tsx:61-95` DC 10 L. Field's trailing prop and its separate label-row layout.
- `components/steps/SplitSection.tsx:107-175` DL 43 L. The train, val and test field blocks are three copies of the same label, NumberInput and example count. Copy: `components/steps/SplitSection.tsx:126`.
- `components/v2/BudgetSection.render.test.ts:1-24` DL 18 L. A copied jiti spawn wrapper. Copy: `components/v2/EdgeCaseView.render.test.ts:1`.
- `components/v2/HardenTree.render.test.ts:1-29` DL 22 L. Copy-pasted jiti spawn wrapper, plus one stylesheet alias. Copy: `components/v2/InputsColumnsCard.render.test.ts:1`.
- `components/v2/HardenTree.test.tsx:528-538` DL 10 L. reviewPage builds the same stub hardening state that the state() helper already builds. Copy: `components/v2/HardenTree.test.tsx:246`.
- `components/v2/HardenTree.test.tsx:646-693` DL 10 L. The JSDOM creation and globalThis assignment block repeats in five places in this file (two in this range). Copy: `components/v2/HardenTree.test.tsx:387`.
- `components/v2/InputsColumnsCard.render.test.ts:1-24` DL 18 L. Copy-pasted jiti spawn wrapper; only the test file name differs. Copy: `components/v2/MetricFilesHint.render.test.ts:1`.
- `components/v2/MetricFilesHint.render.test.ts:1-24` DL 18 L. Copy-pasted jiti spawn wrapper; only the test file name differs. Copy: `components/v2/ModelsSection.render.test.ts:1`.
- `components/v2/ModelsSection.render.test.ts:1-24` DL 18 L. Copy-pasted jiti spawn wrapper; only the test file name differs. Copy: `components/v2/OptimizerSourceLinks.render.test.ts:1`.
- `components/v2/ModelsSection.test.tsx:232-286` DL 18 L. Repeats the JSDOM setup, global save, wizard state object and chip open() helper of the previous dialog test. Copy: `components/v2/ModelsSection.test.tsx:169`.
- `components/v2/OptimizerSourceLinks.render.test.ts:1-24` DL 18 L. Copy-pasted jiti spawn wrapper; only the test file name differs. Copy: `components/v2/RepoPicker.render.test.ts:1`.
- `components/v2/RepoPicker.render.test.ts:1-24` DL 18 L. Copy-pasted jiti spawn wrapper; only the test file name differs. Copy: `components/v2/InputsColumnsCard.render.test.ts:1`.
- `components/v2/RepoPicker.test.tsx:249-279` DL 11 L. render() mounts and unmounts a picker again instead of using mountPicker(). Copy: `components/v2/RepoPicker.test.tsx:173`.
- `components/v2/RepoTargetCard.client.test.tsx:23-59` DL 33 M. Same globals and provider-icon matchMedia stub. Differences: no ResizeObserver or keyboard and pointer globals; adds a scrollIntoView stub. Copy: `frontend/src/features/agent-panel/components/pull-request-follow-ups.client.test.tsx:15`.
- `components/v2/RepoTargetCard.client.test.tsx:232-489` DL 31 L. Six branch-picker tests each re-create the same fetch stub that answers /branches? with JSON and falls through to the plain fetch. Copy: `components/v2/RepoTargetCard.client.test.tsx:296`.
- `components/v2/RepoTargetCard.client.test.tsx:743-768` RT 26 L. Test that both source cards stay after a pick and that no Back button is shown.
- `components/v2/RepoTargetCard.client.test.tsx:906-925` DL 16 L. Inline container, root and render(draft) harness with the full provider tree, copied from the previous test. Copy: `components/v2/RepoTargetCard.client.test.tsx:863`.
- `components/v2/RepoTargetCard.render.test.ts:1-25` DL 17 L. Same jiti spawn boilerplate, looped over two files. Copy: `components/v2/RunOverview.render.test.ts:1`.
- `components/v2/RunOverview.render.test.ts:1-24` DL 18 L. Boilerplate that spawns jiti with JITI_JSX and JITI_ALIAS and checks the exit status. Copy: `components/v2/shortfall-toast.render.test.ts:1`.
- `components/v2/RunPlaceCard.tsx:61-103` DL 26 M. The choice card button repeats SourceCard: the same long class strings, glow span, light sweep, icon tile, title and description. Copy: `components/v2/RepoTargetCard.tsx:1196`.
- `components/v2/StepFrame.render.test.ts:1-29` DL 22 L. Same jiti spawn boilerplate, with one extra stylesheet alias. Copy: `components/v2/RunOverview.render.test.ts:1`.
- `hooks/use-chat-draft.render.test.ts:1-26` DL 18 L. Boilerplate that spawns jiti for one `.client.test.tsx` file. Copy: `hooks/use-inputs-data.render.test.ts:1`.
- `lib/clone-payload.test.ts:19-59` RT 32 L. Separate tests for a metric model equal to reflection, replaced by the code, unnamed by the code, and named by the code. Copy: `lib/clone-payload.test.ts:69`.
- `lib/edge-case-schema.ts:20-97` DL 55 L. Declares the whole edge-case node type family (ScoreCompareNode, DiffNode, TableNode, ChartNode, StepsNode and more). Copy: `frontend/src/shared/types/hardening.ts:66`.
- `lib/engine-contract.ts:4-18` NW 15 M. `usesNativeProposer` checks a set that lists every `OptimizerChoice`.
- `lib/execution-budget-session.test.ts:52-68` RT 17 L. Test for a storage failure in `persist`.
- `lib/execution-budget-session.ts:49-74` DC 26 L. `readBudgetDraft` sanitizes a stored or older budget draft field by field.
- `lib/execution-budget-session.ts:179-193` DC 15 L. `submissionKey()` plus the `submissionIdempotencyKey`/`submissionFingerprint` draft fields (lines 14-15, 69).
- `lib/execution-budget-session.ts:211-222` NL 12 M. `save()`/`persist` machinery with a `persistenceUnavailable` flag and its error handling.
- `lib/optimizer-options.test.ts:49-59` RT 11 L. 'Auto leads' test checks the first id and a length of 5 with no catalog. Copy: `lib/optimizer-options.test.ts:146`.
- `lib/optimizer-options.test.ts:109-123` RT 15 L. Test asserts fallback flags usesFeedback, nativeProposer and supportsIterationLimit on the option views.
- `lib/optimizer-options.ts:24-64` DC 13 L. View fields checking, needsReflectionModel, usesFeedback, supportsIterationLimit and nativeProposer are computed but no component reads them.
- `lib/optimizer-sources.test.ts:33-48` TF 16 L. Tests restate the OPTIMIZER_SOURCES table: the same literal URLs, known keys and missing entries.
- `lib/repo-run.test.ts:274-285` RT 12 L. Three tests change the metric code while metricModel is null and assert that scorer.model is undefined.
- `lib/repo-run.test.ts:794-803` RT 10 L. The SKY-993 test for a chosen folder checks only setupWorthKeeping.
- `lib/repo-run.test.ts:1006-1021` RT 16 L. Second test that a late .env clash rejects with the name LATE. Copy: `lib/repo-run.test.ts:919`.
- `lib/run-floor.test.ts:96-107` RT 12 L. Tests metricModelUnpriced and the unpriced flag. Line 106 compares the function with its own implementation.
- `lib/run-floor.test.ts:245-255` TF 11 L. Test stubs window local mode to prove a local run has no lease minimum.
- `lib/session-state.test.ts:174-192` TF 19 L. Test that a draft with the retired metricModelMode key still loads.
- `lib/session-state.test.ts:379-390` RT 12 L. The test for a setup worth offering back checks only setupWorthKeeping.
- `lib/session-state.test.ts:420-434` RT 15 L. Test of offersLeftSetup, a function with no production caller.
- `lib/session-state.ts:124-152` DC 29 L. offersLeftSetup is exported but no production code calls it.
- `lib/session-state.ts:217-238` DC 22 L. setupWorthKeeping is used only by tests.
- `lib/setup-draft-sync.test.ts:16-28` DL 10 M. Copied registerHooks loader that maps '@/' and './' specifiers to .ts files. Copy: `lib/session-state.test.ts:8`.
- `lib/setup-draft-sync.test.ts:805-828` DL 14 L. Rebuilds the same agent and prefs literals as the previous test. Copy: `lib/setup-draft-sync.test.ts:774`.
- `lib/wizard-steps.test.ts:13-22` RT 10 L. Two tests restate the WIZARD_STAGE_ORDER constant and check that two hand-written constants agree.
- `lib/wizard-v2.test.ts:132-142` RT 11 L. The 'reopened setup' test repeats the changed-default assertion after a JSON round trip of plain data.
- `lib/wizard-v2.test.ts:389-408` RT 20 L. The new-file path test checks only workspacePathIssue.
- `lib/wizard-v2.ts:722-767` DC 46 L. workspacePathIssue is test-only. Its constants at lines 722-739 have no other user.
- Small: `agentic-ide/ReviewPane.client.test.tsx` 190-194 DL 5, 605-609 DL 4; `agentic-ide/draft-changes.ts` 7-13 DC 7; `agentic-ide/review/parts.tsx` 494-509 OA 3; `agentic-ide/review/pycharm-match.ts` 103-103 IC 1, 430-432 OT 3; `agentic-ide/review/pycharm-typo.ts` 331-334 OA 4, 552-555 DC 4; `agentic-ide/review/review-pane.client.test.tsx` 12-76 DL 6; `agentic-ide/split.test.ts` 22-27 OA 6; `components/ModelConfigModal.tsx` 44-49 DC 6; `components/ModelPicker.tsx` 51-56 DC 6; `components/SplitRecommendationCard.tsx` 55-62 DC 8; `components/SubmitNav.tsx` 20-71 OA 5; `components/SubmitSplash.tsx` 1-9 NW 8; `components/steps/SplitSection.tsx` 86-99 DL 9; `components/v2/MetricStep.tsx` 149-152 NW 4; `components/v2/OptimizerSourceLinks.test.tsx` 39-41 NW 3; `components/v2/RepoPicker.test.tsx` 348-358 DL 9; `components/v2/RepoTargetCard.client.test.tsx` 678-741 OA 2; `components/v2/RepoTargetCard.test.tsx` 70-77 RT 8; `components/v2/RepoTargetCard.tsx` 1026-1032 IC 5; `components/v2/RunOverview.tsx` 63-77 DC 4; `components/v2/UnifiedWizard.tsx` 251-251 DC 1; `components/v2/repo-source.test.ts` 18-24 TF 7; `constants.ts` 50-54 DC 5; `hooks/use-execution-budget.tsx` 70-71 DC 2; `hooks/use-hardening.ts` 64-90 DL 6 M; `hooks/use-unified-wizard.tsx` 976-977 DC 2, 1699-1699 DC 1; `lib/budget-limit.test.ts` 242-246 RT 5; `lib/clone-payload.test.ts` 347-354 TF 8; `lib/clone-payload.ts` 183-225 DL 4; `lib/engine-contract.test.ts` 30-34 TF 5, 42-44 TF 3; `lib/inputs-mode.test.ts` 286-291 RT 6; `lib/optimizer-sources.test.ts` 7-15 DL 8; `lib/repo-run.test.ts` 406-408 TF 3, 576-582 RT 7; `lib/run-floor.ts` 28-62 IC 5, 36-63 DC 7, 611-613 DC 3; `lib/session-state.test.ts` 358-364 RT 7, 420-435 RT 1; `lib/session-state.ts` 124-153 DC 1; `lib/setup-draft-sync.ts` 299-316 DC 3; `lib/step-issue.ts` 19-20 DL 2; `lib/wizard-telemetry.ts` 12-18 DL 5; `lib/wizard-v2.test.ts` 97-103 RT 7; `lib/wizard-v2.ts` 160-160 DC 1 M, 339-345 NW 7, 846-846 DC 1

### `frontend/src/features/trajectory` (411 lines)

- `components/CaseResult.render.test.ts:1-31` DL 24 L. The jiti child-process launcher (path, stub, spawnSync, aliases, status assert) is boilerplate copied across *.render.test.ts files. Copy: `frontend/src/shared/ui/settings-row.render.test.ts:19`.
- `components/ClimbChart.tsx:41-58` DL 13 L. The node, winner, edge, halo and grid palette constants are copied. Copy: `components/TrajectoryTree.tsx:31`.
- `components/ClimbChart.tsx:236-402` DL 75 M. Resize observer, maximize scroll lock with Escape, wheel zoom, pinch and pointer-pan handlers are repeated. Copy: `components/TrajectoryTree.tsx:298`.
- `components/ClimbChart.tsx:980-1075` DL 75 L. LayerFade, WinnerBadge, RingSwatch, LegendToggle and LegendDivider are copied from TrajectoryTree. Copy: `components/TrajectoryTree.tsx:1012`.
- `components/ClimbPanel.tsx:151-171` DL 17 L. The newest-item highlight effect with its timer, count ref and live-region message is repeated. Copy: `components/TrajectoryPanel.tsx:121`.
- `components/TrajectoryDrawer.tsx:1240-1290` DC 45 L. PromptDiff `label` and `labelInfo` props and the branches that render them.
- `components/TrajectoryDrawer.tsx:1695-1717` DC 23 L. SectionLabel, including its `large` option for a tool-descriptions label.
- `components/climb-chart.client.test.tsx:14-61` DL 34 L. The jsdom globals, matchMedia and ResizeObserver stubs, message catalog and CSS load hook are set up by hand. Copy: `components/candidate-implementation.client.test.tsx:14`.
- `components/climb-chart.render.test.ts:1-27` DL 20 L. A jiti spawn wrapper that differs from its siblings only by test name and file path. Copy: `components/candidate-implementation.render.test.ts:1`.
- `components/timeline-scrubber.render.test.ts:1-27` DL 20 L. Another copy of the same jiti spawn wrapper. Copy: `components/candidate-implementation.render.test.ts:1`.
- `lib/layout.ts:96-113` IC 12 L. Null check on `lowest`, then a second empty-layout return when `roots.length === 0`.
- `lib/replay.test.ts:210-229` RT 10 L. Five tests compose drawerWidthDefault with opensFileBrowser to check one boolean expression.
- Small: `components/ClimbPanel.tsx` 47-49 DL 3; `components/TrajectoryDrawer.tsx` 145-198 DC 4, 755-761 DL 4, 824-841 IC 5; `components/TrajectoryTree.tsx` 109-134 OA 7; `lib/climb-view-hint.ts` 33-34 NL 1; `lib/climb.ts` 115-120 DL 5; `lib/extract-events.test.ts` 31-40 OT 4; `lib/extract-events.ts` 12-37 DL 7; `lib/transcript.test.ts` 33-40 OT 3

### `frontend/src/shared/layout` (130 lines)

- `account-menu.render.test.ts:16-54` DL 14 L. spawnSync jiti block (binary path, cwd, encoding, JITI env, status assertion) copied twice in this file and in about 35 other *.render.test.ts files. Copy: `shell-nav-controls.render.test.ts:10`.
- `account-menu.test.tsx:65-104` RT 24 L. localIdentity tests repeat the linked, no-name-or-email, offline, unlinked and unknown states that the rendered-menu tests cover. Copy: `account-menu.states.test.tsx:94`.
- `app-shell.tsx:62-113` DL 20 L. Five consecutive route branches return the identical bare `&lt;main className="min-h-dvh" dir={dir}>` wrapper.
- `app-shell.tsx:272-291` DL 16 L. Provider tail (WizardStateProvider, GeneralistPanelProvider, JobsStreamProvider, IntakeHost, agent on/off branches) is copied in both shells. Copy: `mobile-shell.tsx:162`.
- `update-button.client.test.tsx:11-40` DL 26 L. Same setup as shell-nav-controls. Differences: a 127.0.0.1 URL, MouseEvent and DOMRect. Copy: `shell-nav-controls.client.test.tsx:11`.
- `update-button.tsx:97-130` DL 30 L. ProgressRing is a line-for-line copy of the ProgressRing in CliUpdate. Copy: `frontend/src/features/local-usage/components/CliUpdate.tsx:23`.

### `frontend/src/shared/lib` (382 lines)

- `__tests__/blackbox-harness.test.ts:144-153` RT 10 L. The test defines its own 'fit' function that composes effortHarness and keepHarnessEffort, then asserts on it.
- `api-run-source.test.ts:6-31` DL 20 L. The module stub table and registerHooks resolver are copied almost word for word between the two api.ts test files. Copy: `api-account-sync.test.ts:6`.
- `api.ts:3082-3096` DL 11 L. downloadRepositoryArchive and exportAccountData both hand-write the not-ok ApiError block and the blob-to-anchor download steps. Copy: `api.ts:1696`.
- `api.ts:3359-3376` DL 12 L. DatasetSharingMember equals SharingMember, and DatasetSharingState equals SharingState without is_private. Copy: `api.ts:3157`.
- `api.ts:3501-3626` DL 60 M. Dataset and chat sharing repeat the same six calls (get, put, add, update, remove, transfer) that optimizations also have. Only the base path differs. Copy: `api.ts:3199`.
- `api.ts:4530-4542` DL 10 L. SearchResult repeats all ten fields of PublicDashboardPoint and adds only relevance. Copy: `api.ts:4408`.
- `auth.ts:119-196` DL 14 M. verifyBackendPasskey, resolveLocalAccount and provisionBackendAccount each repeat the same internal POST: secret header, JSON body, null on !ok, null on throw. Copy: `auth.ts:143`.
- `auth.ts:402-456` DL 11 L. The same BackendAccount to Auth.js user mapping (id, name, email, groups, role, firstLogin) is written three times, in the email-code, passkey and local providers. Copy: `auth.ts:425`.
- `code-appearance.test.ts:211-261` DL 10 L. The page-code contrast test repeats the nested loops and the now-versus-before assertion of the syntax-color test, with different grounds and old tints. Copy: `code-appearance.test.ts:161`.
- `color-theme.test.ts:11-39` DL 24 L. memoryStorage and cookieJar test doubles are nearly the same as those in legacy-names.test.ts. Three other test files also use a memoryStorage helper. Copy: `legacy-names.test.ts:29`.
- `effort-slider.test.ts:86-95` RT 10 L. The test that the picker never offers a retired level feeds in a list without ultra or ultracode, then asserts they are not returned.
- `formatters.ts:119-130` DL 12 L. formatBytes repeats formatStorageSize: same units, exponent and rounding, but without the later fix for a value that rounds up to 1024. Copy: `storage-size.ts:7`.
- `i18n-vendor-names.test.ts:47-58` RT 12 L. Regex-parses the generated TypeScript catalogs to look for the vendor name again.
- `mcp-clients.ts:656-674` DL 18 L. The 17-language 'Add the server' label for Gemini CLI is a verbatim copy of the Claude Code label. Copy: `mcp-clients.ts:130`.
- `model-catalog.test.ts:142-151` RT 10 L. 'every tab ignores alphabetical and provider order' re-checks smartest, best_value and fastest sorting.
- Small: `__tests__/blackbox-harness.test.ts` 62-70 RT 9, 73-75 OT 1; `account-link.ts` 14-15 NL 2; `api.ts` 527-545 DC 9, 1437-1443 DC 7, 1799-1803 OT 4, 2050-2064 DL 4, 2205-2217 DL 9, 2276-2279 DL 4, 2903-2917 DL 9, 4587-4598 IC 4; `auth.ts` 252-255 NL 3; `chat-export.ts` 134-141 DL 6; `formatters.ts` 18-33 IC 4, 80-80 DL 1, 85-85 NW 1, 134-136 NW 3; `locale.ts` 163-171 NW 9; `messages.ts` 42-44 NW 3 M; `narration.test.ts` 83-90 RT 8; `oauth-finish.test.ts` 20-23 RT 4; `schedule-rule.ts` 383-385 DL 3; `setup-draft.test.ts` 1-8 TF 8; `site-config.test.ts` 41-45 RT 5; `sse.ts` 8-10 NL 3; `telemetry/events.ts` 17-28 DC 5; `terms.ts` 5-8 OT 3; `thinking-segments.test.ts` 138-144 RT 7

### `frontend/src/shared/providers` (18 lines)

- `theme-provider.render.test.ts:1-26` DL 18 M. Boilerplate runner that spawns jiti for one .tsx test, with the same env and alias setup. Copy: `frontend/src/shared/ui/settings-row.render.test.ts:1`.

### `frontend/src/shared/types` (107 lines)

- `api.ts:57-135` NL 78 L. Workflow graph wire types (WorkflowSpec plus 11 helper interfaces) for DSPy workflow runs.
- Small: `api.ts` 40-43 DC 4, 273-281 DC 9; `unified-run.ts` 25-28 OA 3, 38-41 NW 4, 57-65 DC 9

### `frontend/src/shared/ui` (1,762 lines)

- `agent/agent-thread.render.test.ts:1-24` DL 16 L. Copy-pasted jiti spawn harness for one .tsx test file. Copy: `agent/chat-error-banner.render.test.ts:1`.
- `agent/chat-notices.render.test.ts:1-24` DL 16 L. Copy-pasted jiti spawn harness; only the title and file name differ. Copy: `agent/agent-thread.render.test.ts:1`.
- `agent/chat-transcript.render.test.ts:1-25` DL 17 L. Copy-pasted jiti spawn harness, with a small drift (NODE_TEST_CONTEXT is unset). Copy: `agent/agent-thread.render.test.ts:1`.
- `agent/composer-model-menu.client.test.tsx:14-56` DL 38 L. Same setup as cli-accounts, without NodeFilter and the app env. Copy: `frontend/src/features/local-runtime/components/cli-accounts.client.test.tsx:13`.
- `agent/composer-model-menu.client.test.tsx:557-566` RT 10 L. 'a model without effort levels still opens its menu' mounts a model with empty reasoning_efforts. Copy: `agent/composer-model-menu.client.test.tsx:540`.
- `agent/composer-model-menu.client.test.tsx:828-839` RT 12 L. 'OpenRouter priority support enables the fast toggle' clicks Fast on claude-opus-5.5. Copy: `agent/composer-model-menu.client.test.tsx:841`.
- `agent/composer-model-menu.client.test.tsx:890-909` RT 20 L. 'Enter from model search keeps the shared slider' types 'mini', presses Enter and checks pick, slider and folded list. Copy: `agent/composer-model-menu.client.test.tsx:525`.
- `agent/composer-model-menu.render.test.ts:1-27` DL 17 L. Copy-pasted jiti spawn harness looped over two suites. Copy: `agent/chat-transcript.render.test.ts:1`.
- `agent/composer-slash.client.test.tsx:29-70` DL 38 L. Same composer DOM setup as rewind, without the BroadcastChannel override. Copy: `frontend/src/features/agent-panel/components/rewind.client.test.tsx:26`.
- `agent/composer.tsx:1597-1681` DL 22 M. The "@" menu writes the same Fragment, heading and SlashRow block (id, active, onPick, onHover) three times, for a model, a skill and a file. Copy: `agent/composer.tsx:1629`.
- `agent/file-mentions.ts:36-46` DC 11 L. `insertMention` has no production caller. The composer inserts the token through a ProseMirror transaction; only a comment there names this function.
- `agent/file-tiles.render.test.ts:6-25` DL 16 L. Jiti spawn boilerplate for one .tsx test file. Copy: `agent/media-attachments.render.test.ts:6`.
- `agent/fork-button.tsx:5-34` NW 17 L. ForkButton wraps an icon Button in its own TooltipProvider, Tooltip, Trigger and Content that show the aria-label.
- `agent/media-attachments.client.render.test.ts:6-25` DL 16 L. The same jiti spawn boilerplate, with only the test file name changed. Copy: `agent/file-tiles.render.test.ts:6`.
- `agent/media-attachments.tsx:78-101` OA 22 L. MediaIconsContext, IconSlot and SlotIcon let 'a host swap in its own set' of icons.
- `agent/message-markdown.client.test.tsx:18-77` DL 28 M. Large jsdom global setup: window, DOM classes, animation frames, matchMedia, ResizeObserver, customElements. Copy: `agent/message-time-view.test.tsx:12`.
- `agent/message-markdown.client.test.tsx:289-300` RT 12 L. Client test that a streaming mermaid fence shows as code. Copy: `agent/message-markdown.test.tsx:437`.
- `agent/message-markdown.client.test.tsx:363-796` DL 28 L. About nine tests repeat createElement, append, createRoot, act(render), unmount and remove, plus hand-written wait loops. Copy: `agent/message-markdown.client.test.tsx:136`.
- `agent/message-markdown.render.test.ts:1-26` DL 14 L. Hand-written jiti spawn harness: frontend path, spawnSync, JITI_JSX and JITI_ALIAS env, status assert. Copy: `agent/message-time-view.render.test.ts:9`.
- `agent/message-markdown.tsx:622-652` DL 10 M. rehypeHexSwatches has its own tree walk and its own split loop around matches. Copy: `agent/message-markdown.tsx:708`.
- `agent/original-file.client.test.tsx:66-164` DL 16 L. Three XLSX tests repeat building a book, stubbing and restoring fetch, mounting, flushing and reading srcdoc. Copy: `agent/original-file.client.test.tsx:121`.
- `agent/original-file.render.test.ts:1-28` DL 18 L. Same jiti spawn harness, with NODE_TEST_CONTEXT unset. Copy: `agent/message-time-view.render.test.ts:9`.
- `agent/owner-queue-wiring.test.ts:57-191` DL 16 L. Four tests repeat the long injected context for the docs `ask` callback: refs, limits, helpers and no-op setters. Copy: `agent/owner-queue-wiring.test.ts:99`.
- `agent/question-choices.tsx:119-156` DL 18 L. QuestionChoices writes the card classes, number badge classes and label/description markup inline. The CARD and BADGE constants and the AskQuestions row repeat them. Copy: `agent/question-choices.tsx:200`.
- `agent/question-choices.tsx:166-197` DC 32 L. QuestionChoicesSkeleton is exported but never rendered.
- `agent/retry-countdown-button.render.test.ts:1-26` DL 16 L. Same jiti child-process launcher, with only the test path and a timeout changed. Copy: `agent/pasted-text-card.render.test.ts:10`.
- `agent/rewind-button.tsx:7-35` DL 10 L. RewindButton builds TooltipProvider/Tooltip/TooltipTrigger/TooltipContent by hand. Copy: `tooltip-button.tsx:33`.
- `agent/rich-markdown/rich-markdown.render.test.ts:1-25` DL 16 L. Same jiti child-process launcher, with only the test path and NODE_TEST_CONTEXT changed. Copy: `agent/pasted-text-card.render.test.ts:10`.
- `agent/steer-queue-review2.test.ts:58-67` RT 10 L. "R3 delivered but unannounced text cannot be resent after a non-Stop turn end". Copy: `agent/steer-queue.test.ts:86`.
- `agent/steer-queue-review3.test.ts:68-77` RT 10 L. "R3 missing delivery records are unknown, not certainly unread". Copy: `agent/steer-queue.test.ts:68`.
- `agent/steer-queue.test.ts:389-405` RT 15 L. "a failed withdraw keeps the user's steers rather than losing them". Copy: `agent/steer-queue.test.ts:52`.
- `agent/steer-queue.test.ts:621-631` RT 11 L. "a steer delivered to a stopped turn cannot be resent". Copy: `agent/steer-queue-review3.test.ts:29`.
- `agent/thinking-section.tsx:272-287` DC 16 M. liveLine is used only by tests.
- `agent/turn-activity.render.test.ts:11-28` DL 14 L. Whole file is the copied jiti spawnSync harness: cwd, env, alias and status assert. Copy: `agent/suggestion-ghost.render.test.ts:9`.
- `agent/turn-activity.test.tsx:836-978` DL 24 L. Four tests each build host, createRoot, a render closure and manual unmount around TurnActivity. Copy: `agent/turn-activity.test.tsx:606`.
- `agent/use-dictation.render.test.ts:1-28` DL 17 L. Copy of the spawn-jiti wrapper: resolve the frontend folder, spawnSync jiti with JITI_JSX and JITI_ALIAS, assert status 0. Copy: `agent/user-message-rail.render.test.ts:1`.
- `agent/use-dictation.test.tsx:943-957` DL 11 L. The recording strip test mounts Composer inside LocaleProvider and UserPrefsProvider by hand and finds the record button by hand. Copy: `agent/use-dictation.test.tsx:569`.
- `agent/user-message-rail.client.test.tsx:217-261` DL 16 L. Two tests build the box, turns, container and root by hand, then tear them down by hand. Copy: `agent/user-message-rail.client.test.tsx:136`.
- `agent/user-message-rail.render.test.ts:1-26` DL 16 L. Same spawn-jiti wrapper again, with only the test file name and one env key changed. Copy: `agent/ui-block-view.render.test.ts:1`.
- `agent/usercontent.ts:63-76` OA 14 M. UsercontentCsp has a network switch and two domain lists, but the only value in the app is CHART_CSP with everything off.
- `code-editor.tsx:231-264` DC 34 L. streamingLineFadeExtension plugin and the streaming prop.
- `code-editor.tsx:266-297` DC 32 L. flashLinesExtension, its decoration and the flashLines prop.
- `code-editor.tsx:299-315` DC 17 L. ValidationResult type and dedupeIssues helper support only the unused validation console.
- `code-editor.tsx:392-412` DC 21 L. consoleText memo and handleRun callback serve only the unused run/validate path.
- `code-editor.tsx:492-508` DC 17 L. Run button rendered only when onRun is set.
- `code-editor.tsx:592-677` DC 86 L. Validation console UI, fed only by the onRun and validationResult props.
- `confirm-dialog.render.test.ts:1-24` DL 14 L. jiti spawn harness with the same env, alias and exit-code assertion. Copy: `score-chart.render.test.ts:1`.
- `empty-state.tsx:188-207` DL 18 L. Outline action button with link/button branches is copied verbatim from the list variant. Copy: `empty-state.tsx:99`.
- `evolution-morph.tsx:89-108` DL 18 L. Local useReducedMotion hook built on useSyncExternalStore with the same media query and false server snapshot. Copy: `frontend/src/features/landing/components/landing-bits.tsx:43`.
- `export-table-menu.tsx:106-119` DC 14 L. The iconOnly=false branch with a labelled outline button.
- `icons.tsx:55-581` DC 46 L. 23 icon exports have no use outside this file: BookmarkSimple, FileC, FileCpp, FileCss, FileDoc, FileHtml, FileImage, FileLock, FilePdf, FilePy, FileRs, FileSql, FileSvg, FileTs, FileTsx, FileTxt, FileZip, FileXls, ShieldSlash, SkipBack, SpeakerSlash, Storefront, WarningOctagon.
- `inline-error-row.tsx:15-70` DC 25 L. InlineErrorRow props onDismiss, hideIcon and dismissLabel, and the dismiss button.
- `inline-warning-row.tsx:10-68` DL 35 L. InlineWarningRow repeats the InlineErrorRow props, layout, icon slot and dismiss button; only tone tokens, icon and role differ. Its hideIcon and dismissLabel are also never passed. Copy: `inline-error-row.tsx:10`.
- `loading.render.test.ts:1-26` DL 18 L. Same jiti spawn boilerplate. Copy: `language-switcher.render.test.ts:1`.
- `model-chip.render.test.ts:1-25` DL 17 L. Boilerplate that spawns jiti for one .tsx test file. Copy: `local-share-notice.render.test.ts:1`.
- `model-chip.tsx:29-269` DC 66 L. ModelChip props onClone, onRemove, defaultFlag and tooltip, with their fallback-name logic, clone button and remove button.
- `morph-phrase.tsx:16-124` DC 10 L. The settle-after-10-seconds mode (MORPH_FOR_MS, endless flag, settle timer) and the flipClassName prop.
- `motion.tsx:102-151` DC 18 L. TiltCard onClick prop with keyboard handler, button role, tabIndex and cursor logic.
- `primitives/card.tsx:4-38` DC 24 L. Card tracks the mouse with a ref and two handlers to set --spotlight-x and --spotlight-y, and has an empty class string.
- `primitives/sliding-highlight.render.test.ts:7-26` DL 16 L. Jiti spawn wrapper, copied almost word for word in 50 or more *.render.test.ts files. Copy: `repo-files/repo-files.render.test.ts:6`.
- `repo-files/diff-rows.ts:26-98` DL 73 M. The trajectory drawer has its own diffLines, diffWords and pairWordDiffs with two hand-written LCS tables, which repeat lcsDiff, diffLines, diffWords and diffRows here. Copy: `frontend/src/features/trajectory/components/TrajectoryDrawer.tsx:1005`.
- `retry-action-audit.test.ts:79-97` TF 19 L. Test reads AnalyticsEmpty.tsx as text and checks that 'iconOnly: true' is within 240 characters of a message key, through a one-item case table.
- `role-pill.tsx:1-33` OA 31 L. RolePill supports input, output and ignore tones plus className, but its only caller is DatasetEditorView with role="output".
- `score-chart.render.test.ts:7-25` DL 15 L. The same jiti spawn wrapper again. Copy: `settings-row.render.test.ts:7`.
- `selection-bar.tsx:19-43` DL 23 L. SelectionAction is defined again in BulkActionBar with the same props, tooltip and classes, plus a destructive flag. Copy: `frontend/src/features/dashboard/components/BulkActionBar.tsx:41`.
- `share-dialog.render.test.ts:1-27` DL 19 L. Same jiti spawn wrapper, with a 60 s timeout and NODE_TEST_CONTEXT unset. Copy: `xterm-view.render.test.ts:1`.
- `share-dialog.tsx:433-512` DL 14 L. The own-member row and the other-member row repeat the same SettingsRow, key, icon and truncated username label. Copy: `share-dialog.tsx:456`.
- `sidebar-row-status.ts:38-50` NW 13 L. optimizationRowStatus(active) is a one-line ternary, active ? "working" : null, with an eight-line doc comment.
- `still-icons.render.test.ts:1-25` DL 18 L. Whole file is the jiti spawn boilerplate; only the test title and target file differ from its siblings. Copy: `wizard-stepper.render.test.ts:1`.
- Small: `agent/agent-bubble.tsx` 266-269 DC 4; `agent/chat-error-banner.test.tsx` 52-58 RT 7; `agent/chat-transcript.client.test.tsx` 276-278 TF 3; `agent/collapse-rules.test.ts` 43-47 RT 5; `agent/composer-model-menu.client.test.tsx` 249-254 DL 5; `agent/composer-slash.client.test.tsx` 1657-1662 DL 3; `agent/composer.tsx` 167-169 DC 3, 898-898 OT 1; `agent/context-usage.ts` 182-186 OA 5, 200-203 DC 4; `agent/denied-count.ts` 39-47 DL 6; `agent/effort-slider.tsx` 161-161 OA 1, 392-396 DC 5; `agent/file-actions.tsx` 220-227 DL 6; `agent/file-mentions.test.ts` 35-41 TF 7; `agent/file-preview-body.tsx` 66-74 DC 4, 204-208 DL 5; `agent/index.ts` 2-5 DC 4; `agent/markdown-visualization.tsx` 58-67 DL 9, 297-303 DL 5; `agent/media-attachments.tsx` 1233-1237 DL 4, 1654-1682 DC 5; `agent/message-markdown.test.tsx` 379-379 TF 1; `agent/message-markdown.tsx` 157-163 NL 7, 197-200 DL 2; `agent/message-time.ts` 45-53 DC 5; `agent/owner-queue-wiring.test.ts` 342-363 OA 2; `agent/question-choices.tsx` 25-27 OA 3; `agent/rich-markdown/editor.tsx` 65-65 DC 1, 103-120 DL 4; `agent/rich-markdown/markdown.ts` 837-846 OA 6; `agent/slash-commands.ts` 201-203 DL 2; `agent/steer-queue-review2.test.ts` 118-126 RT 9; `agent/steer-queue.ts` 362-381 DC 4 M, 368-377 DL 5; `agent/tagged-content.test.ts` 5-16 DL 9 M; `agent/thinking-section.tsx` 39-134 OA 3; `agent/turn-activity.tsx` 676-677 NL 2; `agent/ui-block-view.client.test.tsx` 384-391 RT 8; `agent/ui-block-view.test.tsx` 505-513 RT 8; `agent/ui-block.ts` 429-437 DL 8, 1085-1088 NW 3; `agent/use-dictation.test.tsx` 831-853 RT 8; `agent/usercontent.test.ts` 48-52 TF 5; `animated-wordmark.tsx` 181-185 IC 5; `app-date-picker.tsx` 34-39 DL 5, 200-206 IC 4; `empty-state.tsx` 140-144 DC 5; `evolution-poses.test.ts` 9-14 TF 6; `excel-filter.tsx` 238-246 OA 3, 446-451 DL 4; `export-table-menu.tsx` 26-26 DC 1; `local-share-notice.test.tsx` 145-166 TF 3; `motion.tsx` 10-25 OA 8; `primitives/badge.tsx` 19-31 DC 6; `primitives/button.tsx` 38-40 DC 3; `primitives/dialog.tsx` 122-147 DC 9; `primitives/table.tsx` 141-151 DC 2; `retry-action-audit.test.ts` 11-14 DC 2; `retry-icon-button.tsx` 16-31 DC 2; `settings-rows-skeleton.tsx` 13-37 DL 4; `share-dialog.tsx` 78-89 DC 3, 241-242 NW 2, 275-285 DL 7; `sidebar-row-status.test.ts` 24-28 TF 5

### `infra/terraform/global` (117 lines)

- `main.tf:195-239` DL 26 M. The production build cache repository and lifecycle policy copy the staging ones. Copy: `main.tf:149`.
- `main.tf:534-639` DC 91 M. github_apply role: OIDC trust, PowerUserAccess, iam:* policy and output.

### `infra/terraform/modules` (54 lines)

- `environment/desktop_releases.tf:11-59` DL 28 M. Public access block, SSE-S3 configuration, deny-insecure-transport policy document and bucket policy. Copy: `environment/tree_store.tf:12`.
- `environment/outputs.tf:22-50` DC 15 L. Module outputs certificate_arn, valkey_endpoint and alarm_topic_arn.
- `environment/variables.tf:236-246` OA 11 L. migrate_task object variable for the migration task size.

### `infra/terraform/scripts` (484 lines)

- `build-push.sh:121-142` DC 22 M. Post-push block that verifies provenance, refreshes credentials and retags the backend image with its tree key.
- `image-key.sh:53-237` DC 183 M. Attribute hashing, context mode checks and _hash_image_key, which compute the tree- key.
- `image-key.sh:257-298` DL 20 L. Six copies of the same git config read, compare and exit-status-1 check. Copy: `image-key.sh:263`.
- `image-key.sh:495-563` DC 64 M. image_key and verify_image_sources.
- `image-key.sh:569-662` DC 94 L. find_fresh_by_key and its _image_reuse_warning helper, with an inline Python counter and lifecycle checks.
- `image-key.sh:692-710` DC 12 L. Manual nextToken and --starting-token pagination loop in latest_cache_ref.
- `tests/test-image-key.sh:417-460` DC 42 M. Lifecycle and freshness tests of find_fresh_by_key.
- `tests/test-image-key.sh:694-804` DL 13 L. About 18 rejection cases repeat the same write-Dockerfile heredoc plus empty image_key assertion.
- Small: `build-push.sh` 160-163 NW 4, 244-249 IC 6; `image-key.sh` 364-387 OT 6; `tests/test-image-key.sh` 328-340 RT 3, 774-779 RT 6; `tests/test-lane-failures.sh` 434-468 DL 9

### `scripts` (34 lines)

- `i18n_sync.py:77-93` DL 16 L. FULL_LANGUAGE_LOCALES lists exactly the same 15 locale tags as the keys of LOCALE_META. Copy: `i18n_sync.py:97`.
- Small: `generate_i18n.py` 293-345 DC 4, 318-322 NL 4, 470-472 DL 3, 638-660 DL 7
