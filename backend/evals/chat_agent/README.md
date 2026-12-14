# Chat-agent eval

This eval runs the setup chat agent on 10 fixed tasks and counts how many it
completes. Use it to compare two versions of the agent loop, its prompts or
its tools.

## What it runs

- The real agent turn: `run_generalist_agent`, with the real prompts and the
  real loop on the `pi` binary.
- The real wizard, code-validation and model-list routes, served in the
  process as MCP tools. The eval needs no backend server and no Postgres database.
- The real model list: the shared model catalog.
- The shell tools of the desktop app (`exec_command`, `write_stdin`,
  `apply_patch`) for a task with a folder. They work on a copy of the
  folder, in the product's command sandbox. The eval deletes the copy when
  the task ends.
- An OpenRouter model (`openrouter/...`) on your own OpenRouter key. Each
  model call is paid on that key. The eval uses no staging account.

## Tasks

`tasks.json` holds the tasks, two of each kind:

| Kind | The task is complete when |
| --- | --- |
| name a run | `job_name` has the asked name |
| pick a model | the asked model is in the asked model field |
| write a metric | `metric_code` is new, passes the static metric check and gives the expected score for each sample |
| fix a failed validation | the broken `metric_code` is replaced, passes the check and gives the expected scores |
| read a long repository file | the reply holds a number from deep in a long file |

The second task of each kind is harder. `name-run-2` also checks the saved
goal. `pick-model-2` makes the agent choose from the model list.
`write-metric-2` has partial scores and outputs that must not raise.
`fix-validation-2` has a second bug that the error message does not name.
`read-long-file-2` needs two long files and a calculation.

Each task has a start `state`, one user `message` and `checks`. A task with a
`folder` gets a small local folder under the state directory. A
`metric_valid` check has `samples`: each sample is a `case`, an `output` and
the `score` that a correct metric gives. The eval runs the metric of the
agent on each sample in a separate Python process.

## Run

The machine needs the `pi` binary and an OpenRouter key in
`OPENROUTER_API_KEY`. The `pick a model` tasks expect Claude Haiku 5.5,
Sonnet 5.5 and Opus 5.5 in the model catalog.

```bash
cd backend
APP_LOCAL_MODE=1 API_HOST=127.0.0.1 APP_LOCAL_STATE_DIR=/tmp/chat-agent-eval \
  OPENROUTER_API_KEY=... uv run python -m evals.chat_agent.run_eval
```

Options:

- `--tasks name-run-1,write-metric-1` runs only those tasks.
- `--model openrouter/anthropic/claude-sonnet-5.5` uses another OpenRouter
  model.

Use a state directory that holds no real local data. The eval adds its task
folders to that directory's picked-folders list.

## Output

The eval prints one JSON line for each task, then one summary line.

```json
{"task": "name-run-1", "kind": "name a run", "completed": true, "model_calls": 2, "tool_calls": 1, "input_tokens": 14069, "output_tokens": 711, "end_reason": "submit", "seconds": 9.5}
{"summary": true, "model": "openrouter/anthropic/claude-opus-5.5", "tasks": 10, "completed": 10, "model_calls": 54, "step_limit": 0, "errors": 0}
```

- `model_calls`: the calls of the agent loop to its model, a forced final
  call included.
- `tool_calls`: the tool calls of the agent that the chat shows. A plan
  share and a repeated wizard write with no change are not in the count.
- `end_reason`: `submit` (the agent ended the turn), `text` (the turn ended in
  plain text), `step_limit` (the loop forced the end) or `error: ...`.
- Token counts include the short side calls that label the thinking. They
  are 0 when the route reports no usage.

The exit code is 0 when tasks ran, 1 when every task ended in an error (for
example, no `pi` binary) and 2 for a setup problem. A crash of the eval
also gives 1.

## Limits

- The eval runs the metric of the agent with no sandbox, as a child Python
  process on the machine, with a 30-second limit. Run the eval only with a
  model that you trust.
- The metric process has no `openascent` helpers (`llm`, `log`, `call`). A
  metric that imports one does not load, and its check fails.
- The samples check the score of the metric. They do not check its feedback
  text.
- The model list is the live catalog, so it can change between runs.
- A task with a folder gets a chat session on an empty in-memory database.
  The agent also gets the `send_feedback` tool there; it cannot
  store feedback, because the chat holds no stored message.
- The shell tools exist only on the Metric and Check screens. On the
  Repository screen the agent has only the two read tools. A read returns
  at most 400 lines, so `read-long-file-2` reads later parts with
  `start_line`. A turn allows 10 reads, so its facts sit in the third
  part of each file (lines 900 and 1100).

## Results on December 8, 2026

| Model | Runs | Completed tasks | Model calls |
| --- | --- | --- | --- |
| Claude Opus 5.5 | 3 | 10, 10, 10 of 10 | 50, 51, 54 |
| Claude Haiku 5.5 | 2 | 5, 6 of 10 | 49, 76 |

The eval is at its ceiling on Claude Opus 5.5. It finds regressions, and it
separates a weaker model from a stronger one. It does not rank strong models.
Some Haiku failures were `PiBridgeError: terminated`, which is an error of the
CLI session and not a wrong answer. These results came from the CLI
subscription relay, which SKY-1208 (remove the CLI subscription relay) removed.
