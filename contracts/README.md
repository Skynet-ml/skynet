# Contracts

This folder holds what the server and the web app must agree on.
Tests of both sides read the same files, so a change that breaks one side fails a test.

## The rule: only add

An open page and an installed desktop app can be older than the server. While an older version is allowed:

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

### Add an event or a field

1. Add it to `schema.json`. The server test fails until you do.
2. Add it to a fixture, and to the expected transcript when it changes what the chat shows.
3. Run the two tests.

The schema is closed: a field that it does not name fails the server test. This is a rule for the
server only. A client never checks a stream with the schema. Names that start with `x_` are for the
fixtures: they stand for an event or a field of a newer server. The server never sends one.

These events stay inside the server and have no entry: `context_state`, `turn_metadata`, `cli_session`,
`subagent_collected`, `subagent_began` and `subagent_notices`.

### Frames, ids and a rejoin

A turn that a client sends with `detach: true` goes on when the client leaves. It needs a `steer_key`, with
which Stop finds it; without one the answer is 422. Its first event has a `turn_id`. The chat's list row
and detail also have the `turn_id` while the turn runs.

- An id is `<log id>:<number>`. The number starts at 1 and grows by 1. Only a detached turn has ids. A
  stream with no ids, or with plain numbers, is valid too.
- `turn_end` is the last event of a detached turn. The reply is saved and charged before it. After it, a
  client joins no more. When neither `done` nor `error` came before it, somebody stopped the turn, or the
  server did: load the stored chat.
- A stream of a detached turn that closes without `turn_end` lost only its connection, also after `done`.
  The client joins again: it sends the whole id of its last event as `Last-Event-ID` to the turn events
  route. With no such header, the route sends the turn from its first event. Another form of the id gives 422.
  A browser sends it as `?last_event_id=`, because the API does not allow that header there.
- A join with no id starts with `turn_replay`, which has no id. Its `last` is the number of the newest event at
  that moment. The events up to it are old. A client shows them, but it does not act on them again.
- 410 means that the server cannot give every event after that id. Load the stored chat. When it still names the
  turn, join once more with no id.
- 404 means that the turn is not one that this person sent in a chat of their own.
- When the log id changes, a client loads the stored chat and starts again from the first event of the turn.
- The server gives each number to one frame of a connection. A new connection can repeat older frames.
  A client ignores a frame whose number is not newer than its last one. A frame with no id goes with
  the frame before it. A client can read two frames in a row with the same number as one with no id,
  because the event stream rules repeat the last id.
- `done` and `error` end the reply. After them, only `turn_stats`, `conversation_title`, `turn_billed` and
  `turn_end` still count. A stream that closes with neither did not say how the turn ended.

### A send that repeats

A client gives each message a random `client_turn_id`: 16 to 64 of the characters `A-Z a-z 0-9 _ -`. When it
does not know if a send arrived, it sends the same request again. One id starts and charges one turn. A client
that got an event of the turn never sends the request again. The answer to a repeat is:

- the stream of the first turn, from its first event, when that turn runs and has ids.
- else a JSON object with `conversation_id`, `turn_id` and `state` (`RepeatedSend` in `schema.json`).
  `finished`: the stored chat holds the reply. `running`: nobody can follow the turn, so load the chat later.

`Content-Type` tells the two apart. When the first send failed before its turn ran, the repeat starts the turn.

`history: "stored"` makes the server build the history from the stored chat. Together with `chat_history`,
`compaction_summary` or `persist: false` the answer is 422.

Stop, a message into the turn, and its withdrawal take `turn:<turn_id>` in place of the `steer_key`, from the
person who sent the turn in their own chat. An approval needs only its `call_id`.

### The recorded turns with ids

`detached` holds both connections of a client that left a turn and joined it again. `joined` is the stream of a
client that opened the chat while the turn ran. A server test writes both with the real log, so change these
files only together with that test.

### The expected file

| Field | Meaning |
| --- | --- |
| `user_message` | What the user sent. The chat was empty before it. |
| `joined_turn` | The user did not send the message here, but opened the chat while this turn ran. |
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
- `requests`: what a local agent asked for (a secret, a link, a move to another computer), and the chats that it
  started. A new state of a request replaces the old one with the same `id`, in its place.
- `todos`: the newest list. `cut_short` marks a list whose turn did not end well.
- `plan`, `start_steps`, `notices`, `model`, `served_model` and `stats`.

These events do not change the transcript: `tool_names`, `media_notice`, `user_input_undelivered`,
`turn_billed`, `turn_replay` and `turn_end`. A client can still act on them.
