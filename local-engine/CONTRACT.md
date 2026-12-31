# Skynet T3 adapter: the contract

T3 Code's server runs unpatched as a sidecar. Skynet talks to it only through the package `adapter/` (`skynet-t3-adapter`).
Background: `docs/T3_RPC_MAP.md` (T3 calls and traps) and `docs/SKYNET_SURFACE.md` (Skynet routes and behaviours).

Labels in this file: **[ran]** = a test here showed it. **[read]** = read in the pinned source, not run.

## 1. Rules

1. Do not edit `t3/`. Pin: `3380463082c370298ea2629be3094dc1de3733db`, orchestration protocol 2.
2. Every `@t3tools/*` and `effect` import goes through `src/t3.ts`. Need a new T3 name? Export it there.
3. `src/types.ts` and `src/chat-stream.ts` have no T3 types. Ask the core owner before you change them.
4. One feature is one file (section 5). Do not import one feature file from another. Shared state goes in `src/context.ts`.
5. Never start a real CLI. Run commands through `env.sh`, and T3 through `test/harness.ts` (sandbox, own HOME, stub shell).
6. Do not commit. Do not write outside this folder. `app-staging` is read only.
7. **Parity with T3: a new T3 feature must break our update.** Each switch over a closed set of T3 kinds (item types, events, request kinds, run and chat states, option kinds) has a case for every kind and ends with `default: unknownKind(name, value)` (`ids.ts`). `unknownKind` takes `never`, so a new kind fails the typecheck.
   - A kind that we do not show stands there by name, with the reason. No silent default branch.
   - In the shipped app an unknown kind must not stop a chat. The chat shows a plain notice, and the log gets the name of the kind.
   - `parity/` compares T3's whole surface with the accepted list. See `docs/UPDATE.md`.

## 2. Commands

```sh
R=/path/to/t3-engine
. $R/env.sh && cd $R/adapter
sh scripts/link-t3.sh                      # link T3's packages; pass another checkout to test another version
run_clean npm run -s typecheck             # must print "adapter: 0 errors"
run_clean node --test test/core.test.ts    # add DUMP=1 before `node` to print each frame
```

Node 26 runs the `.ts` files directly. Use only erasable TypeScript: no enums and no parameter properties.
Put your tests in `test/<feature>.test.ts`. Each test file starts its own server and base folder. Start is about 2 s.
The typecheck does not count one error in T3's own source (`client-runtime/src/connection/routes.ts:287`).

**Fake CLI** (`fake/acp-agent.ts`, account `FAKE_ACCOUNT`, model `default`). The prompt says what it does:
`[[say:text]]`, `[[think:text]]`, `[[tool:name]]` (asks permission), `[[mcp:name]]` (asks permission, then calls the chat's `skynet-*` server), `[[servers]]`, `[[sleep:ms]]`, `[[stream:a|b]]` (a command that prints one line at a time), `[[usage:n/size]]` (context use), `[[t3:tool b64]]` (asks permission, then calls T3's own server with base64 JSON).
`watch()` in `test/harness.ts` checks every frame against `contracts/chat-stream/schema.json`.
**Fake Skynet tools** (`fake/mcp-server.ts`): `startFakeToolServer(owner)`; its tool `whoami` answers `owner=<owner>`.

## 3. Start, sign in, stop

```ts
import { startSidecar, openLocalChat } from "skynet-t3-adapter";
const sidecar = await startSidecar({ entry, baseDir, nodePath, env });
const chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken, stateFile });
// ...
await chat.close();
await sidecar.stop();   // SIGTERM; exit code 0 [ran]
```

- `entry` is `t3/pin/apps/server/dist/bin.mjs`. `env` is the full environment. The CLIs inherit it.
- The server listens on 127.0.0.1 on a free port, or on `port`. `main.ts` saves one port (48140 to 48199) in `<baseDir>/skynet-phone-access.json` and keeps it, so a paired phone finds the server again. With network access on, T3's server listens on all addresses; the headless API and the tool listener stay on 127.0.0.1. [ran] The log is `<baseDir>/sidecar.log`.
- The secret goes to the server on file descriptor 3, not in arguments or `env`. `openLocalChat` exchanges it for a bearer token, and that for a one-time WebSocket ticket. [ran]
- Exit codes 76 (database too new), 77 (managed policy) and 78 (folder in use): do not restart (`FATAL_EXIT_CODES`). `SidecarStartError.code` holds the exit code. The engine's reaction ran with a stand-in server [ran]; T3's own reasons are [read].
- The connection reconnects by itself, 250 ms to 10 s. Open streams resume. A call in flight fails with `disconnected`; read the state before you try again. [ran]
- **One client for each server.** A second sign-in with the same token ends the first one. The first client then gets the state `closed` and the error `refused`; it does not connect again. Skynet must open one `LocalChat` and share it, through `main.ts`.
- **The token signs in for 24 hours after the server start.** An open client keeps its own session for 30 days. A new engine process always starts a new server, so it has a new token. [read]
- `stateFile` remembers imported chats whose permission mode T3 did not confirm. No message passes for such a chat before T3 confirms `approval-required`, also after a restart. [ran] Set it whenever `import` is used. `main.ts` sets it.
- After a crash of the server during a turn, T3 starts its own turn to continue the work. After a clean stop during a turn, the turn ends as stopped. The next start of the server also starts its own turn to continue it. [ran]
- `src/main.ts` is the process that the desktop app starts. Its header describes stdin, stdout and exit codes. It starts T3 again after a crash.
- A browser on another origin needs `T3CODE_DEV_ALLOWED_ORIGINS` or a same-origin proxy. [read] Node needs neither.
- Off in our start: telemetry, OpenTelemetry, provider update checks and installs, and the model manifest download. `enableProviderUpdateChecks: false` also stops the manifest download. [read] These are supported settings (`QUIET_SETTINGS`, `QUIET_ENV`).
- `initialSettings` applies only when the base folder has no settings yet.

## 4. Public interface

The exact types are in `adapter/src/types.ts`. That file is the contract; this is its index.

```ts
interface LocalChat {
  threads: ThreadsApi;         stream: StreamApi;        turns: TurnsApi;
  approvals: ApprovalsApi;     checkpoints: CheckpointsApi;  worktrees: WorktreesApi;
  models: ModelsApi;           providers: ProvidersApi;  usage: UsageApi;
  terminal: TerminalApi;       mcp: McpApi;              import: ImportApi;
  suggestions: SuggestionsApi;
  connectionState: ConnectionState;
  onConnectionState(listener): Unsubscribe;
  close(): Promise<void>;
}
```

- Every failure is a `LocalChatError` with a code: `disconnected | refused | invalid | not_found | unsupported | not_implemented`. `t3Tag` holds T3's own error name. `reason` is for code, for example why a rewind is refused (`RefusalReason`). HTTP and the Python client pass it on.
- **`permissionMode` is required.** T3's default is `full-access`. The adapter checks it at runtime and throws `invalid`. [ran] Use `requirePermissionMode` in each new place that sends a mode.
- The caller makes chat ids and message ids. The same `messageId` gives the same T3 command id. T3 then stores it once. [ran]
- **A message id is unique over all chats**, because T3 stores it as one global key. Use a UUID, not "m1".
- `ChatSnapshot.steer` and some fields of `CliInfo` can be `null`. This means that the CLI says it only when a session starts. Do not hide the feature then.
- A finished call means that T3 stored the command, not that the CLI did the work. Watch the stream for the result.

## 5. Files, owners and T3 calls

All rows work against the real T3 server with a fake CLI. The last column names the test file in `adapter/test/`.
A real vendor CLI did not run here.

| File | Method | T3 call | Test |
| --- | --- | --- | --- |
| `sidecar.ts`, `main.ts` | `startSidecar`, `stop`, the engine process | `bin.mjs --bootstrap-fd 3` | core, main, restart |
| `connection.ts` | connect, call, subscribe | bearer token, WS ticket, RPC | core, restart |
| `shell.ts` | live list of chats and folders | `orchestration.subscribeShell`, `getArchivedShellSnapshot` | shell |
| `stream.ts`, `frames.ts` | `stream.open`, `loadEarlier` on the open stream | `orchestration.subscribeThread`, history over HTTP | stream, frames |
| `threads.ts`, `project.ts` | `create`, `list`, `watch`, `get`, `loadEarlier`, `rename`, `setArchived`, `setPinned`, `delete`, `fork`, `search` | `projects.mutate`, `thread.*`, `orchestration.launchThread`, `searchThreads` | threads |
| `turns.ts` | all methods | `message.dispatch`, `thread.stop`, `queue.*`, `queued-run.*`, `assets.persistChatAttachments` | turns |
| | `stopSubagent` | `subagent.stop` | turns: only the refusal of an unknown id |
| `account-policy.ts` | account switch at the limit, on `send` | `provider.switch` | account-policy |
| `approvals.ts` | all methods | `runtime-request.respond`, `thread.user-input.dismiss` | approvals, concurrent |
| `checkpoints.ts`, `worktree-files.ts` | all methods | projection, `getTurnDiff`, `checkpoint.rollback` | checkpoints |
| `worktrees.ts` | all methods | `vcs.*`, `subscribeWorktreeSetup` | worktrees |
| `models.ts` | `list`, `listClis` | `server.getConfig` | models |
| `providers.ts`, `pty.ts` | accounts, sign-in, sign-out | `subscribeServerConfig`, `server.updateSettings`, `terminal.*` | providers |
| `usage.ts` | `limits`, `context` | `ServerProvider.usageLimits`, projection | usage |
| `suggestions.ts` | `watch` | projection | models, headless: only a CLI without suggestions |
| `terminal.ts` | `open` | `terminal.*` | terminal |
| `diagnostics.ts` | `read`, `stopProcess`, `openLogs` | `server.getProcessDiagnostics`, `server.getTraceDiagnostics`, `server.getConfig`, `shell.openInEditor` | diagnostics: the Finder only with a fake |
| `wrapped.ts` | `read` | `server.getWrappedHistory` | wrapped |
| `mcp.ts` | `register`, `unregister`, `detachInheritedTools`, `failures`, `signIn`, `signInFinished` | `server.updateSettings`, `thread.tool-overrides.set`, `server.getConfig`, `provider.mcpSignIn.*` | core, concurrent, children |
| `phone-access.ts`, `exposure.ts` | `phoneAccess`: `watch`, `setNetworkAccess`, `setTailscale`, `createLink`, `cancelLink`, `revokeDevice`, `revokeAllDevices` | `/api/auth/*`, `subscribeAuthAccess` | phone-access |
| `import.ts`, `pending-imports.ts` | `scan`, `import` | `agentSessions.*`, `server.listAcpRegistrySessions` | import, main |
| `headless.ts` | `startHeadless` | none, only `LocalChat` | headless, and `python/` |

**Rewind.** Files go back only for a chat in its own worktree. T3 has no restore of files at this pin for a chat in a plain project folder, so such a chat rewinds only the conversation. `rewindOptions` says so with `project_folder`. [ran]
The list, `diff` and the live chat use the same filter for checkpoints.

Each factory is `createX(context: Context): XApi` and is already wired in `index.ts`. `Context` has `connection` and `shell`.
Helpers: `newCommandId`, `origin`, `toModelSelection`, `toSummary`, `toStatus`, `requirePermissionMode` in `ids.ts`; `shell.until(test)` waits until a stored command shows in the list. `id("text")` in `t3.ts` makes a T3 id.

## 6. Events: T3 state to `contracts/chat-stream`

`stream.open` sends one `snapshot`, then `frame`, `chat`, `connection` and `error` updates. After a reconnect that could not resume, it sends a new `snapshot`. Replace the drawn chat then.
`FrameBuilder` compares T3's new state with what it already sent. It does not translate single T3 events, so a repeated event cannot repeat a frame. A history is the same function on an empty builder.
**T3 does not stream an answer word by word.** It sends whole paragraphs, at most one update each 400 ms (`assistantStreaming.ts`). An answer of one paragraph arrives at its end. T3's setting has only `paragraph` and `turn`. [read]
**Refusal.** T3 can refuse `subscribeThread` for a short time. The adapter logs the T3 error. It tries again up to 5 times while the chat is in the list. Then, or when the chat is not in the list, it sends an `error` update. A stream never stops without one. [ran]
**Older turns.** The first snapshot has the newest turns. `OpenChat.loadEarlier()`, over HTTP `POST /v1/stream/loadEarlier`, adds a page and sends a new snapshot. Live frames go on. [ran]

| T3 state | Frame |
| --- | --- |
| `assistant_message` | `message_patch` (`phase` commentary or final; blank line before a second message) |
| `reasoning` | `reasoning_patch` |
| `command_execution`, `file_change`, `file_search`, `web_search`, `dynamic_tool`, `subagent` | `tool_start`, `tool_output` (commands only, live), `tool_end` (whole result); always `native: true` |
| pending approval / question | `pending_approval` (with the command text; kind `mcp_tool` for an MCP call) / `user_input_request`, then `approval_resolved` / `user_input_resolved` |
| `todo_list`, `proposed_plan` | `todo_update`, `plan` |
| `system_notice`, `error` item, `notification`, `run_interrupt_result`, `handoff`, `fork`, `feedback_request` | `provider_notice` |
| `secret_request`, `link_request`, `handoff_request`, `thread_created` | `agent_request` (the newest state, with the same `id`) |
| a kind that this version does not know | `provider_notice`, and a log line |
| context use of the CLI | `context_usage` |
| `compaction` | `compaction_start`, `compaction` |
| run completed | `done`, `turn_end` |
| run failed | `error`, `turn_end` |
| run stopped | `turn_end` only |
| `user_message`, `checkpoint`, queue | not a frame: `snapshot.messages`, `chat.checkpoints`, `chat.queued` |
| `approval_request`, `user_input_request`, `run_interrupt_request` items | not a frame: the pending request or the end of the run shows them |

Cost stays `null`: T3 has no cost for a turn.
`requests.*` answers an `agent_request` while its status is `pending` and it is `answerable`. T3 sends no frame after the turn, so each answer returns the new state.
The value of a secret goes from the card to T3 and into no frame, log or answer. An answer from a secret store (`reference`) is not connected.

## 7. Skynet's tools for one chat

T3 cannot define an MCP server on a thread. It can only switch servers that its settings define.

1. `mcp.register` writes the settings entry `skynet-<hash of chat id>` with `enabled: false`, URL and bearer token.
2. `threads.create` passes `toolOverrides.mcpServers[name] = true` for that thread only.
3. `unregister` removes the entry when the chat is deleted.

- The override wins over `enabled: false`, because T3 applies overrides before it filters (`packages/shared/src/agentTools.ts:80`, `apps/server/src/mcp/resolveAgentTools.ts:28`). [read] The fake agent got the server and called it with the right token. [ran]
- A second chat without an override did not get the first chat's server. [ran] Two chats in one folder waited for approval at the same time, and each call reached only its own server. [ran]
- **Leak 1:** `thread.fork` copies the overrides (`ThreadForkService.ts`). `fork` must register a new entry, then send `thread.tool-overrides.set` (source name off, own name on), before the first message. It does. [ran]
- **Leak 2, partly open:** a chat that an agent starts with T3's own `t3-code` tools inherits the parent's overrides (`OrchestratorMcpService.ts:4276`). In its first turn it has the parent chat's Skynet tools and identity. T3 has no setting against this, and Skynet's tool server sees the same token for both. The adapter switches the entry off when the child is idle for the first time (`detachInheritedTools`). [ran] Until then:
  - with `approval-required` the child asks before it calls such a tool [ran]; a child of a `full-access` chat does not ask [read];
  - messages that follow each other without a pause can keep the entry for more than one turn. [ran]
- T3 refuses an override change while the thread has unfinished work. [read]
- Keep the URL and token of a chat the same for its whole life. A change makes Claude and Codex reopen the session on the next turn. ACP agents seem to keep the old one. Skynet makes a new token for each turn today, so its backend must change here. [read]
- A settings write for another chat does not restart a running session, because only enabled servers count. [read]
- T3 adds its own `t3-code` MCP server to each session. I found no off switch. [read]

**Gaps, no workaround now:** Muse and Pi get no user MCP servers, so no Skynet tools (`docs/user/tools.md:113`). OpenCode 1.x gets them only when T3 starts its server. An ACP agent without HTTP MCP support does not get a direct HTTP server. [read]

## 8. Permission modes for ACP agents [read]

`approval-required` asks. `auto-accept-edits` asks for commands. `auto` and `full-access` approve by themselves. File reads never wait. ACP agents cannot rewind their own conversation: after `rewind`, the next turn starts a new session with the kept history.

## 9. Headless API (`src/headless.ts`)

Schedules, PR watch, restart and `/cli-mcp` start chats without a UI, so Python calls this API.

- 127.0.0.1 only. Each request needs `Authorization: Bearer <token>`; compare it in constant time. Refuse a request with an `Origin` header.
- `POST /v1/<group>/<method>` with a JSON array of arguments, for example `POST /v1/turns/send ["chat-1", {"messageId":"<uuid>","text":"hi"}]`. Answer: `{"result": ...}` or `{"error": {"code", "message", "t3Tag"?, "reason"?}}`. Allow a fixed list of methods only.
- `GET /v1/stream/<chatId>`: one `ChatUpdate` per line (NDJSON). A closed request stops the stream. The file header lists the other routes.
- `python/skynet_t3_client.py` is the client for Skynet's backend.
- A `LocalChatError` maps to: `invalid` 400, `not_found` 404, `refused` 409, `unsupported` 422, `not_implemented` 501, `disconnected` 503.
- The caller gives `permissionMode` here too. Skynet's rule that unattended turns decline approvals stays in Skynet.

## 10. What stays in Skynet

T3 has no match for: the extra usage readers, the Claude organisation policy, and automatic decline for unattended turns.
The adapter itself does the account switch at the limit. T3's own option `autoResumeLimitedThreads` stays off.
