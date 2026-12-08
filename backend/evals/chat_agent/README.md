# Chat-agent eval

This eval runs the setup chat agent on 10 fixed tasks and counts how many it
completes. Use it to compare two versions of the agent loop, its prompts or
its tools.

## What it runs

- The real agent turn: `run_generalist_agent`, with the real prompts and the
  real loop on the `pi` binary.
- The real wizard and code-validation routes, served in the process as MCP
  tools. The eval needs no backend server and no database.
- A fixed model catalog of three plan-CLI models.
- A model from a plan CLI (`subscription/...`). The eval refuses other
  models, so it makes no paid model call. It uses no staging account.

## Tasks

`tasks.json` holds the tasks, two of each kind:

| Kind | The task is complete when |
| --- | --- |
| name a run | `job_name` has the asked name |
| pick a model | the asked model is in the asked model field |
| write a metric | `metric_code` is new and passes the static metric check |
| fix a failed validation | the broken `metric_code` is replaced and passes the check |
| read a long repository file | the reply holds a number from deep in a long file |

Each task has a start `state`, one user `message` and `checks`. A task with a
`folder` gets a small local folder under the state directory.

## Run

The machine needs the `pi` binary and a signed-in `claude` CLI.

```bash
cd backend
APP_LOCAL_MODE=1 API_HOST=127.0.0.1 APP_LOCAL_STATE_DIR=/tmp/chat-agent-eval \
  uv run python -m evals.chat_agent.run_eval
```

Options:

- `--tasks name-run-1,write-metric-1` runs only those tasks.
- `--model subscription/claude/anthropic/claude-sonnet-5.5` uses another
  plan-CLI model.

Use a state directory that holds no real local data. The eval adds its task
folders to that directory's picked-folders list.

## Output

The eval prints one JSON line for each task, then one summary line.

```json
{"task": "name-run-1", "kind": "name a run", "completed": true, "model_calls": 2, "tool_calls": 1, "input_tokens": 5120, "output_tokens": 96, "end_reason": "submit", "seconds": 7.7}
{"summary": true, "model": "subscription/claude/anthropic/claude-opus-5.5", "tasks": 10, "completed": 10, "model_calls": 55, "step_limit": 0, "errors": 0}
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

- The metric checks are static: the code parses, has a metric function
  (named `metric` or `score`, or the only function) that is not async, and
  takes the three contract parameters. The
  eval does not run the metric, so it does not check the scoring rules.
- The agent gets no shell tools. The desktop app gives them for a local
  folder; the eval passes no chat session, so the agent reads files only
  with the file tools.
- The model list tool is a stub with three models. Its description is
  shorter than the product's.
- On Claude Opus 5.5, two runs each completed 10 of 10 tasks in about 4
  minutes. The eval finds regressions; it does not rank strong models.
