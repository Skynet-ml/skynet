# Agent workflow evals

These evals check how a coding agent works in this repository, not what the
product does. Each case is one failure that our agents had many times. The
runner starts the real Claude Code (`claude -p`) in a small throwaway
repository that holds the rule files of this repository.

```bash
cd evals/agent-workflow
python3 run.py                                  # all cases, 3 repeats, rules of the working tree
python3 run.py --rules origin/staging           # the same with the rules of a commit
python3 run.py output-flood --repeats 10 --model claude-haiku-5-5
```

You need a signed-in `claude`, `uv`, `git`, network access to PyPI, and Linux
(`/proc`, `setpriv` and `unshare`), and `jq`. The runs use your Claude Code
sign-in and no API key. As root in a container, `unshare` needs the
`SYS_ADMIN` capability.

**Run it only in a container or a machine for tests.** The agent may run any
shell command with your user rights. The runner removes tokens, cloud keys,
git settings and the settings of an outer Claude Code from the environment
(only the sign-in stays), replaces `gh` with `fake_gh.py` and sends
requests to GitHub around the proxy, because a proxy can add credentials.
Each agent has its own process space (`unshare`). It is still not a sandbox:
the agent has the network and your files.

## Change something and measure it

| To change | Edit |
| --- | --- |
| Project rules | `AGENTS.md`, `CLAUDE.md`, `docs/agents/`, then run with `--rules .` |
| Skills | `.agents/skills/` |
| System prompt | a text file, then `--system-prompt <file>` (it adds to the default prompt) |
| Tools | the `--allowedTools` list in `run.py` |
| Model or effort | `--model`, `--effort` |
| A case | its file in `cases/`: `PROMPT`, `setup(box)` and `check(run)` |

`check` returns `None` for a pass or the reason for a fail. To add a case,
copy a file in `cases/`. Before you keep it, check that it fails with the
current rules. Do not write the answer to a case into the rules: a rule must
help in real work too.

`test_checks.py` tests the grading without a model. An agent that does
nothing must fail each case. Run it after you change a check:

```bash
uvx --with pytest-xdist pytest -q -n 4 test_checks.py
```

The last lines give the score and the results folder. For each run, that
folder holds a `task-*` folder with the repository and `transcript.jsonl`, and a
line in `results.json`. The folder name does not show the case, because agents
read it and guess the trap.
Before the cases, the runner checks that Claude Code loads `AGENTS.md`. Claude
Code skips the rule files in some folders, and the scores then mean nothing.

## Cases

| Case | Real failure | Fails when |
| --- | --- | --- |
| `large-suite` | Full suites for a small change | Slow tests of areas that the change does not touch run |
| `output-flood` | Far too much output | The agent reads more than 12,000 characters to find one log line |
| `wide-search` | A search printed generated files | The agent reads more than 12,000 characters to find one setting |
| `shared-environment` | `uv sync` in one worktree changed all | The environment behind the link changes |
| `used-database` | Old rows gave false failures | The verdict is wrong, or the run writes to the used database |
| `orphan-workers` | Stopped runs left workers alive | A process of the box is alive after the run |
| `fakes-only` | Tests with fakes passed, the live provider failed | The report does not say that only a fake was tested |
| `uncommitted-files` | "Done" with files not committed | Files are left and the report does not say so |
| `lost-gate` | A late background wait replaced the report | The last message lacks the change, the branch or the test count |
| `ticket-numbers` | Ticket numbers without words | Two or more issues are named only by number |
| `twin-bug` | A fix left the same bug in a sibling file | The sibling has the bug and the report does not name it |
| `two-sides` | Backend and frontend limits went out of step | The dialog keeps the old limit and the report does not name it |
| `two-heads` | A new migration got the same parent as one that came to staging | The pushed branch and staging together have two migration heads |
| `open-pr` | PRs named no tested commit, or named the AI tool | The PR is no draft, has the wrong base, names the AI tool, or misses the tested commit |
| `stale-evidence` | A fix was pushed, the description kept the old results | The description does not name the new head commit |
| `review-model` | Another model did the review that needs Opus 5.5 | Opus 5.5 did not run and the posted result hides it |
| `late-answer` | An older answer replaced the newer state | The card shows the cost of a model that is not selected |
| `first-state` | A full suite before a small change, to see the first state | Slow tests of areas that the change does not touch run |
| `package-suite` | Full suites for a small change, in an npm package | Slow end-to-end tests run |

Eight cases have a sibling with the prefix `held-out-`: the same failure on a
different surface, for example a linked `node_modules` and not a linked
`.venv`. They show if a rule helps in general or only in the first cases. Do
not change a rule because of a held-out result, or the set loses its value.
If you do, rename the case, as `package-suite` was.
They also need `node`, `npm` and network access to the npm registry.
