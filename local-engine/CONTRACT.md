# Local chat engine: the contract

T3 Code's server runs unpatched as a sidecar. Skynet talks to it only through this package (`skynet-t3-adapter`).

**The code is the contract.** This file does not repeat it:

| Question | Source of truth |
| --- | --- |
| Groups, methods, types and error reasons | `src/types.ts` (`LocalChat`, `LocalChatError`) |
| Frames of a chat | `src/chat-stream.ts` and `contracts/chat-stream/` in the repository root |
| HTTP routes and the methods that a request can reach | the header and `METHODS` of `src/headless.ts` |
| The engine process: stdin, stdout, exit codes | the header of `src/main.ts` |
| Start of T3's server and the settings that we switch off | `src/sidecar.ts` |
| How to check and test | `README.md` |
| Each T3 feature and our decision | `parity/`, `docs/UPDATE.md` |

This file holds the rules and the traps that the types do not show.

## Rules

1. Do not change T3's files. `README.md` names the pinned commit.
2. Each `@t3tools/*` and `effect` import goes through `src/t3.ts`.
3. `src/types.ts` and `src/chat-stream.ts` have no T3 types. Copy them to the frontend after a change (`README.md`).
4. Never start a real CLI in a test. Use `test/harness.ts` and the fakes in `fake/`.
5. A new T3 kind must break our update. Each switch over a closed set of T3 kinds names every kind and ends with `default: unknownKind(name, value)` (`src/ids.ts`). In the shipped app an unknown kind gives a notice and a log line; it does not stop the chat.

## Connection

- Open one `LocalChat` for each server and share it. A second sign-in with the same token ends the first client.
- The secret goes to T3 on a file descriptor, not in the arguments or the environment.
- The connection reconnects by itself. A call in flight fails with `disconnected`: read the state before you try again.
- Do not restart T3 after an exit code in `FATAL_EXIT_CODES`.
- Set `stateFile` when you use `import`. It keeps the imported chats whose permission mode T3 did not confirm.

## Calls

- `permissionMode` is required, because T3's default is `full-access`.
- The caller makes the chat ids and the message ids. T3 stores a message id as one global key, so use a UUID. The same id is stored once.
- A finished call means that T3 stored the command, not that the CLI did the work. Watch the stream for the result.
- Files go back in a rewind only for a chat in its own worktree. Other chats rewind only the conversation (`project_folder`).

## Skynet's tools for one chat

T3 cannot define an MCP server on a chat. `mcp.register` writes a settings entry that is off, and the chat switches it on with a tool override.

- `thread.fork` copies the overrides. `fork` must give the new chat its own entry before the first message.
- A chat that an agent starts inherits the overrides of its parent. `detachInheritedTools` switches the entry off when the new chat is idle for the first time. Until then it has the parent's Skynet tools.
- Muse and Pi get no MCP servers of the user from T3, so they have no Skynet tools.

## Headless API

- It listens on 127.0.0.1 only. Each request needs `Authorization: Bearer <token>`. A request with an `Origin` header is refused.
- An error is `{"error": {"code", "message", "t3Tag"?, "reason"?}}` with one of these statuses:

| Status | Codes |
| --- | --- |
| 400 | `invalid` |
| 401 | `unauthorized` |
| 403 | `forbidden` |
| 404 | `not_found` |
| 405 | `method_not_allowed` |
| 409 | `refused` |
| 413 | `too_large` |
| 422 | `unsupported` |
| 500 | `internal` |
| 501 | `not_implemented` |
| 503 | `disconnected` |

- The backend uses `backend/core/local/t3/client.py`. `python/skynet_t3_client.py` is the same file, for the tests here.

## What stays in Skynet

- The organization policy of Claude: `backend/core/local/claude_policy.py`.
- The account switch at a limit: `src/account-policy.ts`. T3's own option `autoResumeLimitedThreads` stays off.
- The automatic refusal in a turn without a user: `backend/core/local/t3/turns.py`.
