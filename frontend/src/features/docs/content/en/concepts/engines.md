An engine is the search method that proposes new versions of your repository. Skynet has four native engines and **Auto**. Every engine works on repositories. This page says what each one does, when to pick it, and which settings it has.

Read [How optimization works](/docs/concepts/optimization) first if you do not know which engine fits your task.

## Quick comparison

| Engine       | Coding agent settings              | Max iterations setting |
| ------------ | ---------------------------------- | ---------------------- |
| Auto         | No                                 | No                     |
| GEPA         | No                                 | No                     |
| Best-of-N    | No                                 | No                     |
| AutoResearch | Yes                                | No                     |
| ShinkaEvolve | No. It has its own editor setting. | Yes                    |

The wizard marks GEPA and Auto as optimizers that use the feedback text from your scorer.

## Auto

Auto is the default for every run. It works in two phases:

1. It explores with GEPA, AutoResearch and ShinkaEvolve.
2. It continues GEPA from the best version that the exploration found.

**Pick it when** you do not know which engine fits. This is the best place to start.

## GEPA

"Reflective evolution with a Pareto front of versions." The reflection model reads the score and the feedback of each case and writes a better version. GEPA keeps a front of versions that are each best on some cases.

**Pick it when** your scorer gives specific feedback, and you want a strong single engine.

## Best-of-N

"Independent proposals from the reflection model; keep the best." Each proposal is independent of the others. Skynet re-scores the top proposals on the validation cases.

**Pick it when** you want a simple baseline to compare with other engines.

## AutoResearch

A coding agent runs research rounds. It edits, scores and keeps what helps until the budget runs out.

**Pick it when** a good change needs several steps of investigation.

## ShinkaEvolve

"Evolves many versions in parallel islands and learns which models improve them most." It is an evolutionary search over a population of candidates, with mutations and crossovers that a model writes.

**Pick it when** you want broad exploration and you have a larger budget.

## Settings

### Budget

| Setting         | Default | Range                                                       |
| --------------- | ------- | ----------------------------------------------------------- |
| Max scorer runs | 200     | 1 to 100000                              |
| Max iterations  | Off     | 1 to 1000. Only ShinkaEvolve. |

One scorer run is one call of your scorer on one case. The final re-score of the starting version and the winner does not count against **Max scorer runs**.

### Coding agent settings

Every step that writes a candidate is a coding agent step. The agent runs in the sandbox. Pi is the default agent.

These settings apply to AutoResearch. Each agent offers only the reasoning efforts it supports.

| Setting                      | Default | Range                                            |
| ---------------------------- | ------- | ------------------------------------------------ |
| Coding agent                 | Pi      | Pi, Codex, OpenCode, OpenCode V2, Prime Agent, Aider, mini-SWE-agent, SWE-agent, OpenHands, OpenHands SDK, Qwen Code, Antigravity SDK, Fabric, Terminus, Goose, Hermes Agent, eve, Grok Build, DeerFlow, Cline, Kimi Code, Code Puppy, Custom command |

### ShinkaEvolve settings

| Setting                                 | Default                                                     |
| --------------------------------------- | ----------------------------------------------------------- |
| How new versions are written            | Single model call. The other option is "Coding agent (Pi)". |
| Islands                                 | 2 (1 to 8)                                                  |
| Migration interval                      | 10                                                          |
| Parent selection                        | Weighted. Other options: Power law, Beam search.            |
| Diff edits / Full rewrites / Crossovers | 60% / 30% / 10%. They must add up to 100%.                  |
| Archive size                            | 40                                                          |
| Parallel evaluations                    | 2                                                           |
| Parallel proposals                      | 2                                                           |

## Related pages

- [How optimization works](/docs/concepts/optimization)
- [Metrics and scorers](/docs/concepts/scorers)
- [Runs](/docs/concepts/runs)
- [Billing](/docs/concepts/billing)
