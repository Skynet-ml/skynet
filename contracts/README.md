# Contracts

This folder holds what the server, the web app and the iPhone app must agree on.
Tests of all three sides read the same files, so a change that breaks one side fails a test.

## The rule: only add

An installed app stays old for months. While an older app version is allowed:

- Add events and add fields. Do not remove or rename one.
- Do not change the type or the meaning of a field.
- Do not make a client depend on a new field. An older server does not send it.

A client keeps an event or a field that it does not know as "unknown", and goes on.

## `chat-stream/`

The events of `POST /optimizations/generalist-agent`, `POST /optimizations/generalist-agent/compact` and
`GET /optimizations/generalist-agent/turns/{turn_id}/events`.

| File | Content |
| --- | --- |
| `schema.json` | A JSON Schema for one frame. `$defs` has one entry for each event name. |
| `fixtures/<name>.sse` | A recorded stream with synthetic data. |
| `fixtures/<name>.expected.json` | The transcript that each client shows for that stream. |

| Side | Test |
| --- | --- |
| Server | `backend/core/api/tests/test_chat_stream_contract.py` |
| Web | `frontend/src/features/agent-panel/lib/stream-contract.test.ts` |
| Swift | `ios/Packages/SkynetCore/Tests/SkynetCoreTests/Chat/` |

### Add an event or a field

1. Add it to `schema.json`. The server test fails until you do.
2. Add it to a fixture, and to the expected transcript when it changes what the chat shows.
3. Run the three tests.

The schema is closed: a field that it does not name fails the server test. This is a rule for the
server only. A client never checks a stream with the schema. Names that start with `x_` are for the
fixtures: they stand for an event or a field of a newer server. The server never sends one.

These events stay inside the server and have no entry: `context_state`, `turn_metadata`, `cli_session`,
`subagent_collected`, `subagent_began` and `subagent_notices`.

### Frames, ids and a rejoin

- A frame can have an `id:` line with a whole number that increases. A stream with no ids is valid.
  The id of the turn's log and a colon can come before the number (`<log id>:<number>`). When the log
  id changes, a client loads the stored chat and starts again from the first event of the turn.
- After a lost connection, a client asks for the events after its last id.
- The server gives each number to one frame of a connection. A new connection can repeat older frames.
  A client ignores a frame whose number is not newer than its last one. A frame with no id goes with
  the frame before it. A client can read two frames in a row with the same number as one with no id,
  because the event stream rules repeat the last id.
- `done` and `error` end the turn. After them, only `turn_stats`, `conversation_title` and `turn_billed`
  still count. A stream that closes with neither did not say how the turn ended.

### The expected file

| Field | Meaning |
| --- | --- |
| `user_message` | What the user sent. The chat was empty before it. |
| `stop_after` | The user stops the turn after this many events. Later events change nothing. |
| `checkpoints` | What the chat shows after `after_events` events, while the stream is still open. |
| `transcript` | What the chat shows after the stream closed. |

A repeated frame does not count as an event here.

### The transcript

It is a neutral form of the chat. Each client has its own state, and its test projects that state to
this form. The expected values are what the web app shows today.

An empty value is left out: `null`, `false`, `""`, `[]` and `{}`. Numbers compare by value. The
transcript has no local times and no words that a client writes itself.

| Field | Meaning |
| --- | --- |
| `state` | `streaming`, `done`, `error`, `stopped` (by the user) or `lost` (the stream closed with no end). |
| `error_code`, `error_message` | The server's code. The message only when there is no code. |
| `conversation` | The `id` and the `title`. A new title counts only while the chat still has the cut one. |
| `messages` | The messages, oldest first. See below. |
| `approvals`, `questions` | What waits for the user. An `expired` question takes a late answer as a message. |
| `compacting` | A compaction that runs now. |
| `context`, `goal`, `suggestions` | The newest report of each. |

A message has a `role`, a `text` and an `id` when the server gave one. A user message can have `steer`
(sent into the running turn), `compaction` and `side_cents`. An assistant message can have:

- `thinking` and `narration`: parts of text. `after_tools` is how many tool calls the message had when
  the part began. This gives the part its place. A tool call and reply text end a part of `thinking`.
- `tools`: the calls in the order of their start. A `pending` call has no `id`. Its `tool_start` takes
  its place. `output` is live output, and the result replaces it. A subagent's own text is in
  `transcript`, with `after_tools` counted over the calls that name it as `parent_id`.
- `todos`: the newest list. `cut_short` marks a list whose turn did not end well.
- `plan`, `start_steps`, `notices`, `model`, `served_model` and `stats`.

These events do not change the transcript: `tool_names`, `media_notice`, `user_input_undelivered` and
`turn_billed`. A client can still act on them.
