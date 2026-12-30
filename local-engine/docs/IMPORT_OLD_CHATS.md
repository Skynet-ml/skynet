# Bring Skynet's old local chats into T3

The adapter part exists: the `resume` field of `threads.create`. The Skynet part (steps 1 to 5 below) does not exist yet. `S` is `t3/pin/apps/server/src`, `C` is `t3/pin/packages/contracts/src`, `B` is `app-staging/backend/core`.

## What Skynet has

| Data | Where |
| --- | --- |
| Chat: title, pin, archive time | table `agent_conversations` (`B/storage/models.py:2096`) |
| Messages: role, text, tool calls, model, time | table `agent_messages` (`B/storage/models.py:2507`) |
| Worktree: project, path, branch | table `chat_worktrees` (`B/storage/models.py:2203`) |
| Fork source | table `chat_forks` (`B/storage/models.py:2184`) |
| The CLI session: `provider`, `account`, `cwd`, `resume_id` | file `cli-session.json` in the chat's local folder (`B/service_gateway/agents/cli_turn.py:169`, `:832`) |

The CLI itself has the full memory of the chat in its own session file. The `resume_id` names it.

## What T3 accepts from outside

| Way | Memory of the agent | Old messages visible in T3 | Limits |
| --- | --- | --- | --- |
| **A.** `thread.create` with `importedNativeThread` (`C/orchestrationV2.ts:3749`) | Yes. The first message resumes the CLI session. | No. The T3 chat starts empty. | One T3 chat for each CLI session and account. We choose the chat id. |
| **B.** `agentSessions.import` (`S/project/AgentSessionImporter.ts`), for Claude, Codex and Pi | Yes | Yes, text only | It takes all recent sessions of a folder, also those that are not from Skynet. Newest 200 messages of a session, 100 sessions, 30 days. T3 chooses the chat id. |
| **C.** `server.importAcpRegistrySession`, for ACP agents | Yes | Yes, if the agent can replay its history | One session at a time. The agent must have a session list. T3 chooses the chat id. |
| **D.** MCP tool `t3_thread_import`: any messages, 2,000 at most | No. It is only text. | Yes | T3 refuses it unless the caller is a linked T3 environment (`S/mcp/toolkits/project/handlers.ts:766`). Skynet would have to act as one. Do not use it. |

What I know, and how:

- **A, run once** against the real T3 server with a fake ACP agent. T3 loaded the stored session, and the agent answered in it. The T3 chat showed only the new messages.
- **A through `resume` is tested** in `adapter/test/threads.test.ts`, with the same fake agent.
- **A for Claude and Codex: not run with a real CLI.** Both adapters resume `nativeThreadRef.nativeId`, which this way sets (read in source). Do the hand check below.
- **B and C are tested** in `adapter/test/import.test.ts`, with fake session files and a fake agent.
- **D is read in source only.**

T3 has no event or command for a client that writes old messages into a chat. Do not write into T3's SQLite file: its format can change in each update.

## Recommendation: way A, and Skynet keeps the old messages

1. Do it for one chat, when the user opens it or sends the first new message. No big move of all chats.
2. Create the T3 chat with **Skynet's own chat id**. Then no table of id pairs is necessary.
   - `resume: { sessionId: resume_id }`. The adapter gets the driver from the account.
   - `model.account` = the T3 account with the same CLI home as the Skynet `account`. A different home does not have the session.
   - `folder` = the chat's project folder. For a worktree, `workspace` = `{ type: "existing-worktree", path, branch }` with the values of `chat_worktrees`. The folder must be the `cwd` of the session.
   - Title from Skynet, and the user's permission mode. Never leave the mode out.
   - The chat's `skynet-*` tool server, as for a new chat.
3. Set pin and archive with `threads.setPinned` and `threads.setArchived`.
4. The UI shows the PostgreSQL messages first, read only, and then the T3 messages. A line marks the border.
5. Keep the PostgreSQL rows. They are the only full copy of the old messages and tool cards.
6. Create these chats **before** the user can import whole folders (way B). Otherwise T3 already holds the session under its own id. In the other order, T3 does not import a session that a chat owns (`unlessNativeThreadOwned` in the importer, read in source).

**When there is no usable CLI session** (no `resume_id`, the CLI deleted its file, or the folder is gone): create a normal T3 chat with the same id. Show the old messages in the same way. Put a short text of the last messages in front of the user's first new message, so the agent has some context. Skynet must choose this way itself: see the checks below.

## What is lost

- The old messages are not in T3's search. Skynet must search PostgreSQL too.
- No fork, rewind or checkpoint at an old message. These work from the first new message. A fork from the end keeps the agent's memory only as far as the CLI can fork its session.
- Old tool cards, plans and diffs stay Skynet data. T3 does not know them.
- The link between a fork and its source stays in `chat_forks`. T3 shows two separate chats.
- Token use and cost of the old turns do not go into T3's numbers.

## Why not way B for Skynet chats

Way B shows old text inside T3, and needs no mixed view. But it takes the user's other sessions of the folder too, drops tool cards, stops at 30 days and 200 messages, and gives new ids. Keep it for its own purpose: sessions that the user made in a terminal.

## What `resume` checks

T3 stores any session id without a check. If two chats name the same session, T3 moves it to the second chat and says nothing (`S/orchestration-v2/ProjectionStore.ts:4067`). So the adapter checks first. A refusal leaves no chat.

| Case | ACP agents with a session list | Claude and Codex |
| --- | --- | --- |
| Empty session id, unknown account, or a new worktree | refused | refused |
| Another chat of this project has the session | refused | refused |
| The session does not exist | refused, `not_found` | **not seen.** The chat exists, and its first message fails |
| The session is from another folder | refused | **not seen** |

- T3 has no call that checks one Claude or Codex session. **Skynet must look for the session file before it calls `create`.** Claude: `<config home>/projects/<cwd, each character that is not a letter or digit as "-">/<id>.jsonl`. Codex: `<config home>/sessions/YYYY/MM/DD/rollout-*-<id>.jsonl`, or `.jsonl.zst`.
- For a missing Claude session, T3 answers the first message with "Claude session … has no conversation to resume". I ran this with no Claude CLI. The text for Codex is not known.
- An ACP agent without a session list gives `unsupported`. This also occurs in the first seconds after a start, before T3 checked the agent. Try again then.
- Some ACP agents list only the sessions of the project folder. Then a session of a worktree gives `not_found`.

## Hand check for Claude and Codex

Use a test account. It sends two or three short messages, which use the account's plan. Do all steps once with Claude and once with Codex.

1. Make a config home and a folder for the check:
   ```sh
   export CHECK="$HOME/t3-hand-check"; mkdir -p "$CHECK/claude" "$CHECK/codex" "$CHECK/project"; cd "$CHECK/project"; pwd -P
   ```
2. Sign in with the **test account**.
   - Claude: `CLAUDE_CONFIG_DIR="$CHECK/claude" claude auth login`
   - Codex: `CODEX_HOME="$CHECK/codex" codex login`
3. Make the old session, in `$CHECK/project`.
   - Claude: `CLAUDE_CONFIG_DIR="$CHECK/claude" claude -p "The code word is PLUM-47. Answer OK."`
   - Codex: `CODEX_HOME="$CHECK/codex" codex exec --skip-git-repo-check "The code word is PLUM-47. Answer OK."`
4. Find the session id. It is the UUID at the end of the file name.
   - Claude: `ls "$CHECK"/claude/projects/*/`
   - Codex: `find "$CHECK/codex/sessions" -name "rollout-*"`
5. Go to `local-engine` and continue the session through T3. Replace `ID`.
   ```sh
   NODE=../node/node-v26.15.1-darwin-arm64/bin/node
   $NODE fake/import-hand-check.ts claudeAgent "$(which claude)" "$CHECK/claude" "$CHECK/project" ID
   $NODE fake/import-hand-check.ts codex "$(which codex)" "$CHECK/codex" "$CHECK/project" ID
   ```
   It passes when the first line shows `mode approval-required` and the assistant's `text` is `PLUM-47`. If T3 shows no model, or the wrong one, add the model name as the last argument.
6. Run step 5 again with the id `11111111-2222-4333-8444-555555555555`. It passes when the assistant has an `error` frame and no `PLUM-47`. Write the Codex text in this file.
7. Delete `$CHECK`. The script deletes its own T3 folder.

The script starts its own T3 server with an empty data folder. It does not touch the Skynet app or `~/.t3`.

`resume` uses `importedNativeThread`. It is in T3's client contract, but T3's own screens do not use it. If an update of T3 removes it, the typecheck and the test in `threads.test.ts` fail.
