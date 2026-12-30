## T3 Code client-to-RPC map (commit 3380463082)

R = the T3 Code checkout, CT = `R/packages/contracts/src`, CR = `R/packages/client-runtime/src`, S = `R/apps/server/src`. Static reading only; nothing was run or built.

Notation: `In -> Out`; (S) = stream. Bare `rpc:N` = `CT/rpc.ts:N`; `orch:N` = `CT/orchestrationV2.ts:N`; `cmd:N` = `CR/operations/commands.ts:N`.

### Traps first
| Trap | Detail | Evidence |
|---|---|---|
| Default runtime mode is `full-access` | Always set `runtimeMode` explicitly | CT/providerPolicy.ts:25-32 |
| Protocol version 2 | `/ws` returns 426 `orchestration_protocol_incompatible` without it | CT/environment.ts:15; CR/connection/compatibility.ts:45; S/ws.ts ~5195-5215 |
| Browser origin | Cookie auth from a foreign origin is rejected. Use bearer + wsTicket, `T3CODE_DEV_ALLOWED_ORIGINS`, or a same-origin proxy | S/auth/EnvironmentAuth.ts:867-965 |
| Muse and Pi get no user MCP servers | Only T3's own | R/docs/user/tools.md:~114; R/packages/provider-muse/src/server/adapter.ts:1941 |
| Network by default | Telemetry tier `minimal`; model manifest fetched from GitHub; update checks on | CT/settings.ts:438,1579; S/provider/ModelManifest.ts:28 |

### 1. Start, auth, shutdown, telemetry
| Item | Answer | Evidence |
|---|---|---|
| Command | `t3 serve` (forces no browser, no cwd auto-project) | S/cli/serverCommand.ts:119; S/cli/config.ts ~215-520 |
| Flags | `--mode --port --host --base-dir --dev-url --no-browser --bootstrap-fd --auto-bootstrap-project-from-cwd --log-websocket-events --tailscale-serve[-port] --lan [cwd]` | S/cli/serverFlags.ts |
| Env | `T3CODE_HOME, T3CODE_PORT, T3CODE_HOST, T3CODE_MODE, T3CODE_NO_BROWSER, T3CODE_LOG_LEVEL, T3CODE_DEV_ALLOWED_ORIGINS, T3CODE_DEV_AUTH_TOKEN` (web mode with dev URL only) | S/cli/config.ts ~80-160, :277 |
| Base dir | state in `<base>/userdata` (`dev` when a dev URL is set and base not explicit) | S/config.ts:160 |
| Bootstrap envelope | one JSON line on the fd (`desktopBootstrapToken` etc.); exit 76 bad DB, 77 policy, 78 dir owned | S/bootstrap.ts; CT/desktopBootstrap.ts |
| Pairing | `serve` prints token and `/pair#token=`; one-time TTL 5 min; desktop bootstrap 24 h. CLI `t3 auth pairing create`, `t3 auth session issue` (direct bearer) | S/startupAccess.ts; S/auth/PairingGrantStore.ts:326,344,458; S/cli/auth.ts:106-386 |
| Exchange | `POST /oauth/token` -> bearer; `POST /api/auth/websocket-ticket` -> `/ws?wsTicket=`; `POST /api/auth/browser-session` (cookie); `GET /api/auth/session` | CT/environmentHttp.ts:545-631; CR/authorization/remote.ts `bootstrapRemoteBearerSession` |
| Scopes | Standard client scopes include `providers:manage`, `settings:write`, terminal, filesystem | CT/auth.ts:31-176 |
| Descriptor | `GET /.well-known/t3/environment` gives `orchestrationProtocolVersion`, capabilities | CT/environment.ts:304 |
| Client runtime | You supply platform services: connection store, cache, CloudSession, ClientPresentation, AnalyticsDevice, connection source. Then `layerWithOptions` | CR/platform/{capabilities,persistence,source}.ts; CR/connection/layer.ts:188 |
| Shutdown | SIGTERM; server reconciles runs. No shutdown RPC found. `t3 serve` stop CLI only marks state | S/bin.ts; S/serverRuntimeStartup.ts ~575-596 |
| Telemetry off | `DO_NOT_TRACK=1`, `T3CODE_TELEMETRY_ENABLED=false`, or `T3CODE_TELEMETRY_TIER=off`; RPC `server.setTelemetryTier` (rpc:1344); OTel `T3CODE_OTEL_SDK_DISABLED` | R/packages/shared/src/otelEnvironment.ts:260-356; CT/settings.ts:435 |

### 2. Projects and threads
Commands go through `orchestration.dispatchCommand` -> `{sequence}`, error `DispatchCommandError` (orch:5139). Command union orch:3706-4286.

| Feature | Call | Types / notes | Evidence |
|---|---|---|---|
| List projects + threads, live | `orchestration.subscribeShell` (S) or `GET /api/orchestration/shell` | `OrchestrationV2ShellStreamItem`; `afterSequence`+`eventLogId`, may answer snapshot-required | orch:3253; CR/state/shell.ts:133, shellSnapshotHttp.ts:49 |
| Project CRUD | `projects.mutate` (`project.create/update/delete`) | `ProjectMutation -> Project`; `createProject cmd:592`, `:612`, `:639` | rpc:1881; CT/project.ts:244-269 |
| New / scratch / clone / browse | `projects.createNew/ensureScratch/createFromThread`, `projectClone.*`, `filesystem.browse` | browse replaces native folder picker | rpc:1804-1935 |
| Open thread | `orchestration.subscribeThread` (S) | `OrchestrationV2SubscribeThreadInput -> ...ThreadStreamItem`: `synchronized{eventLogId}`, `snapshot{projection,historyCursor,hasMoreHistory}`, `event{sequence,event}`, text deltas | orch:4935,5108 |
| History | HTTP `/threads/:id`, `/transcript`, `/bounded`, `/history` | need protocol headers | CT/environmentHttp.ts:754-793; CR/state/threads.ts, threadHistoryController.ts |
| Create | `orchestration.launchThread` | `ThreadLaunchInput{projectId,title,modelSelection,runtimeMode,interactionMode,workspaceStrategy,initialMessage?} -> {threadId,projection,resumed,sequence?}`; or command `thread.create` | orch:~4700 |
| Archive / delete / rename | `thread.archive/unarchive/delete/metadata.update` | `cmd:720,726,663,852`; also pin, snooze, settle, tag, group, visit | orch:3706+ |
| Archived list | `orchestration.getArchivedShellSnapshot` | | rpc:2431 |
| Search | `orchestration.searchThreads`, `searchThread`, `searchThreadStream` (S) | `SearchThreadsInput{projectIds,titlesOnly,...}` | orch:4870-4881; CR/state/threadSearch.ts |
| Reconnect | supervisor: backoff 1 s to 300 s, 75 s sync timeout, 15 s ping; resume by `afterSequence`+`eventLogId` | | CR/connection/supervisor.ts:55-60,256; CR/rpc/protocol.ts; CR/state/resumeThread.ts |

### 3. Turns
| Feature | Call | Notes | Evidence |
|---|---|---|---|
| Send | `message.dispatch`; client `startThreadTurn` | `dispatchMode`: `start_immediately, queue_after_active, steer_active{targetRunId}, restart_active, defer_start`; `deliveryIntent auto/steer/restart`; per-turn `modelSelection` | orch:~4042-4090; cmd:941 |
| Attachments | `attachments.createUploadUrl/delete`, `assets.persistChatAttachments/createUrl` | 100 max; image 10 MB, images 80 MB total, file 50 MB, direct 2 GB | rpc:1995-2013; CT/chatAttachment.ts:15-20,225-237 |
| Steer / queue | `queue.resume`, `queued-message.promote-to-steer`, queued-run cancel/reorder/edit | `cmd:1342,1356,1370,1381,1404`; mode `auto/queue/steer/restart`; compaction blocks steering | CR/state/composerDispatch.ts:16,34 |
| Interrupt / stop | `run.interrupt{holdQueue?}`, `subagent.stop`, `thread.stop`, `provider-session.detach`; RPC `orchestration.forceStopThread` | `cmd:1087,1271` | orch:4619+ |
| Resume after restart | server-side at startup if setting `continueThreadsAfterServerUpdate` (per project too); held queued runs need `queue.resume` | default value not checked | S/orchestration-v2/ProviderRuntimeRecoveryService.ts:800-812,1306,1424-1458; CT/settings.ts:1348 |
| Model and options | `ModelSelection{instanceId,model,options?}`; `thread.model-selection.set`, `provider.switch` | | CT/modelSelection.ts:23 |
| Permission mode | `approval-required, auto-accept-edits, auto, full-access`; `thread.runtime-mode.set` | per provider: `ServerProvider.supportedRuntimeModes`, `server.getProviderRuntimeModeLimits` (rpc:903); `cmd:892` | CT/providerPolicy.ts:25 |
| Plan mode | `thread.interaction-mode.set` `default/plan`; implement via `sourcePlanRef{threadId,planId}` | toggle shown if `showInteractionModeToggle`; `cmd:903` | CT/providerPolicy.ts:45 |
| Subagents | turn items + child threads; `getThreadFamily`, `subagent.stop` | | orch:2316-2559; CR/state/threadSubagents.ts |
| Background commands | `orchestration.subscribeCommandOutput{threadId,itemId}` (S): `{kind: replace/append,text,truncated,running}`; `getNativeChildWork`, `stopWorkflow` | | rpc:2530-2563; CR/state/commandOutput.ts |
| Compaction | send `/compact` as message text; `idleCompaction?` field | | CR/state/contextWindow.ts:24,278,296 |
| Context use | derived from projection | only if `reportsContextWindow` | CR/state/contextWindow.ts:146 |
| Prompt suggestion | `subscribePromptSuggestion{threadId}` (S) `null or {runId,text}` | Claude/Codex per settings comment | CT/settings.ts:1691 |

### 4. Approvals and questions
| Item | Shape | Evidence |
|---|---|---|
| Answer | command `runtime-request.respond{threadId,requestId,decision?,feedback?,answers?,attachmentsByQuestionId?,modelSelection?,answeredBy?}` | orch:~4183; cmd:1187,1200 |
| Decisions | `accept, acceptForSession, acceptAlways, decline, cancel`. Offer only the request's `options[{decision,label,warning?,scope?:"project"}]` | CT/providerPolicy.ts:58,72; CR/state/threadRequests.ts:293 |
| Kinds | `command, file-read, file-change, mcp-elicitation, permission` | CT/providerPolicy.ts:49 |
| Question answers | `Record<questionId, string or string[]>` plus attachments | CR/state/pendingUserInput.ts:20,178 |
| Dismiss | `thread.user-input.dismiss{requestId}` | cmd:1216 |
| Pending list | `derivePendingThreadRequests`; child-thread approvals atom | CR/state/threadRequests.ts:547,693 |
| Other prompts | `secrets.answerRequest/storePasted`, `agentFeedback.answerRequest`; items secret/link/handoff/feedback_request | rpc:2761-2772; orch:~2208-2293 |

### 5. Fork, rewind, diffs, git, PRs
| Feature | Call | Evidence |
|---|---|---|
| Rewind + file restore | `checkpoint.rollback{threadId,scopeId,checkpointId,restoreFiles?}`; needs `supportsConversationRollback` | cmd:1227; CR/state/threadCheckpoints.ts:23 |
| Fork / side chat / merge back | `thread.fork{sourceThreadId,targetThreadId,sourcePoint,sideChat?}`, `thread.merge_back` | cmd:1291,1310,1328,513 |
| Diffs | `orchestration.getTurnDiff` (rpc:2394), `getFullThreadDiff` (rpc:2400); `review.getDiffPreview/getDiffFileContents/getBranchCommits` | rpc:2193-2205 |
| Worktrees | `workspaceStrategy` on launch; `vcs.createWorktree/removeWorktree`; `subscribeWorktreeSetup` (S); `threads.moveWorkspace` | rpc:1913,2126,2164,2171 |
| Git | `subscribeVcsStatus` (S), `vcs.pull/listRefs/createRef/switchRef/init`, `git.runStackedAction` (S) `GitRunStackedActionInput -> GitActionProgressEvent` | rpc:2089-2188 |
| PRs / issues | `pullRequests.*` (rpc:1417-1638), `issues.*` (1648-1716), `git.resolvePullRequest/preparePullRequestThread` | |
| Source control setup | `server.discoverSourceControl`, `sourceControl.signInStart/Wait/Cancel`, clone, publish | rpc:1215,1750-1841 |

PR/issue features need a source-control host account; per-host CLI requirements not verified.

### 6. Providers
Built-ins: codex, claudeAgent, cursor (Grok Build also runs on it per the adapter), githubCopilot, fx, kiro, opencode, pi, muse, antigravity, ACP registry (S/provider/builtInDrivers.ts:33+).

| Feature | Call | Types / notes |
|---|---|---|
| List, state, models, options, skills, slash commands | `server.getConfig` (rpc:851), `subscribeServerConfig` (S, 2574), `server.refreshProviders` | `ServerProvider` CT/server.ts:294: installed, version, status, auth, models, usageLimits, versionAdvisory, updateState |
| Install / update | `provider.install.start/cancel/subscribe(S)/remove`; `server.updateProvider` | rpc:912,986-1005; `setup.canInstall` |
| Sign-in | `provider.auth.start/respond/complete/cancel/logout/subscribe(S)` | `ProviderAuthState`; interaction `browser, deviceCode, terminal, credentials, plaintextStorage` |
| Terminal sign-in | Yes: render `interaction{type:"terminal",output,outputOffset}`, reply `{type:"terminal",data,size}` | CT/providerSetup.ts:34-105. `callbackMode: server/client`; loopback callbacks assume same machine |
| Multiple instances/accounts | `settings.providerInstances[id]{driver,displayName,environment,enabled,config}` | CT/providerInstance.ts:79; CT/settings.ts:1799,2534. Codex `homePath/shadowHomePath`, Claude `homePath` (settings.ts:851,926) |
| Env vars | `environment:[{name,value,sensitive}]`, redacted on read | CT/providerInstance.ts:40-66 |
| Custom ACP agent | instance config `{source:"local",commandPath,commandArgs,authMethodId?,customModels?}` | R/packages/provider-acp-registry/src/settings.ts:10-69; registry RPCs rpc:1227-1295 |
| Usage | `ServerProvider.usageLimits`, `server.getUsageSummary` (1369), `provider.consumeResetCredit` (920) | usage reading may need `usageAccess:"allowed"` |

### 7. MCP
| Question | Answer | Evidence |
|---|---|---|
| Add for environment | `server.updateSettings{patch:{mcpServers:{name:{enabled,transport}}}}` (null removes). stdio or http; no SSE | CT/settings.ts:2341,2563; CT/agentTools.ts:35-134 |
| Add for project | `patch.setProjectMcpServer{projectId,name,server}` / `removeProjectMcpServer` | CT/settings.ts:2565-2569 |
| Per thread | No ADD. `thread.tool-overrides.set` only toggles by name (`{mcpServers:{name:boolean},skills}`); takes effect on a session (re)start | CT/agentTools.ts:155; S/mcp/resolveAgentTools.ts |
| Per provider instance | No such setting found | |
| Scope | `providers:manage` | CT/settings.ts:2605-2640 |
| Reserved names | `t3-code`, `t3-code-direct` | docs/user/tools.md |
| Who does not get them | Muse, Pi; OpenCode 1.x on a by-URL server. ACP agents without URL-server support get stdio plus gateway-signed ones only | docs/user/tools.md:~110-118; R/packages/provider-acp/src/server/adapter.ts:1277-1362 |
| Other exclusions | Cursor/Grok team MCP policy can block; Antigravity skips names already in its profile | R/packages/provider-cursor/src/server/adapter.ts:~3369; S/provider/Drivers/AntigravityDriver.ts:850 |
| Inspect / sign in | `tools.list`, `tools.agentMcpServers` (read-only), `mcpGateway.*`, `provider.mcpSignIn*` | rpc:1036-1043,2047-2075 |
| T3's own MCP | injected as `t3-code`; capabilities orchestration, worktree, pull-requests, issues always, preview/device conditional. No off switch found | S/orchestration-v2/ProviderSessionManager.ts:943-955; S/mcp/toolkits |

### 8. Other
| Feature | Call | Evidence / notes |
|---|---|---|
| Terminal | `terminal.open/attach(S)/observe(S)/write/resize/clear/close`, `subscribeTerminalMetadata`(S) | rpc:2211-2246,2567; CT/terminal.ts:259-490; CR/state/terminalSession.ts |
| Files | `projects.listEntries/readFile/writeFile/searchEntries/searchContents/listIgnoredFiles` | rpc:1845-1875 |
| Browser preview | `preview.open/resize/adjust/close/list/reportStatus`, `subscribePreviewEvents`(S), `subscribeDiscoveredLocalServers`(S). Server has its own headless browser (`serverBrowser:true`); may need `t3 browser setup` | rpc:2251-2314; S/environment/ServerEnvironment.ts:325; S/preview/PreviewBrowserHost.ts; S/server.ts:1071 |
| Skills / slash commands | `ServerProvider.slashCommands/skills/workspaceSnapshots`; `disabledSkills` honoured only by Claude, Codex, OpenCode, Copilot | docs/user/tools.md |
| Import sessions | `agentSessions.scan/import` (docs index says Claude, Codex, Pi); ACP session list/import | rpc:1978-1984 |
| Schedules | `scheduledTasks.subscribe(S)/upsert/setEnabled/delete/runNow` + webhook token/deliveries | rpc:2690-2715 |
| Settings | `server.getSettings/updateSettings`, `upsert/removeKeybinding`; server settings only | rpc:831-837,1196-1202 |
| Voice | HTTP `/api/voice/*` (cloud transcribe, synthesis) | CT/environmentHttp.ts:867-1002 |

### Missing for a custom client (lives in apps/web or desktop)
| Desktop only (`DesktopBridge`, CT/ipc.ts:1146+) | Web app only (rebuild yourself) |
|---|---|
| Auto-update of the app; OS notifications and badge; appshots; native dialogs and drag-out; Apple speech | All UI: timeline, markdown, diff rendering, composer, command palette |
| SSH environment setup and tunnels; WSL; server exposure/Tailscale toggles (server flags exist) | Drafts, prompt stash, client settings, keybinding dispatch, themes (apps/web/src/*Store.ts) |
| Embedded webview preview: annotation/element pick, browser data import, passkeys, PiP (apps/desktop/src/preview) | Onboarding/first run, project grouping and scan UI |
| Local provider-auth callback relay; stored connection catalog | Microphone capture and read-aloud (apps/web/src/speech) |

T3 cloud account required: T3 Connect / relay only (S/cloud; apps/web/src/cloud). Local and bearer pairing need none. client-runtime does already give reducers, outbox, saved drafts and thread state (CR/state).

### Not determined
- Request/response field details for PR, issue, scheduled-task and preview types (names only).
- Whether `preview` agent automation works fully with only the server browser and a custom client (stream-view protocol and automation host handshake not traced).
- Default of `continueThreadsAfterServerUpdate`.
- Whether any setting disables T3's orchestration MCP (none found).
- Per-provider support for steer, fork, rollback and subagents: check capability flags at runtime.
- Line numbers marked `~` are approximate.

