# Scope: shape-agnostic case result view

Verdict: build smaller. One view renders the scorer SDK contract the same way for any metrics and any feedback.

Problem & who: A Skynet user opens a candidate in the run drawer to see why each case scored as it did. Today the case view fits one scorer's output (Lighthouse-style notes). Other scorers look different or lose data.

Bucket: surprise & delight. The case view reads the same for every scorer, so the user trusts it.

Metric: every scorer return shape that the SDK accepts renders with no lost field. Unit tests cover the shapes: score only, score + feedback, named scores, minimize direction, metric_error, run_failed, images, long text.

Ideal (limit): The scorer returns `{score, feedback?, scores?}`. The view shows exactly that: the score, the feedback, and the named scores, in one fixed layout. Nothing guesses from text patterns.

Constraints:
- law: the SDK gives only numbers and an optional direction, with no scale. Scorer stdout is capped at 1 MB for each call. Images are capped at 2 MB for each call.
- recommendation (removed): 0..1 score scale, the Lighthouse note format.

## Decisions log

1. The case view renders the contract only: the score, the feedback and one fixed list of named scores. Delete the Lighthouse parser (`parseNotes`, `NoteBlocks`, `MetricsBlock`, `FindingList`).
2. The `minibatch_feedback` event carries structured fields: `feedback` (the scorer's text only) and `scores` `{name: {score, feedback?, direction?}}`. Delete the `NAMED_SCORE_LINE` regex parse.
3. Existing runs with flattened text show as plain text through the same renderer. There is no legacy regex path.
4. A failed case shows a failed state. The event carries `status` (`metric_error` or `run_failed`) and `error`, and `score` may be null. The cell is marked failed. The focused case shows "Scorer failed" or "Run failed" with the error text in place of the feedback. `coerceMinibatch` keeps these events.
5. The cells shade by rank (lowest to highest in the set), and a minimize run flips the color. Delete the 0..1 rule in `caseShade` and the fixed 0.9/0.5 limits in `scoreTone` and `unitScore`.
6. Case ids stay "Case N" (index + 1). The backend sets ids from the case list index.
7. One shared `CaseResult` component replaces all four renderers: the drawer case grid, `ReplayStepDetail` `ScoreBlock`, `MinibatchPanel`/`FeedbackBlock`, and `VersionFeedback`.
8. The backend keeps the 4096-character cap on each scorer text field: the feedback, the error, each named score's feedback and the merged feedback. The view shows the first 40 lines of a long text and a "Show more" control. The image byte cap stays.
9. The feedback text and each named-score note render with the chat renderer (`MessageMarkdown`), as in Codex. Codex does not detect the type of unfenced text, so the view does not either. Fenced code gets a highlighted block, and a fence with no language gets a guessed language. A fenced SVG renders as an image. Raw HTML shows as code.
10. Build it here, in the desktop-live-reload worktree, uncommitted. No Linear issues for now.

## v1 files

Backend:
- `backend/core/service_gateway/optimization/blackbox/feedback.py`: `emit_scorer_feedback` emits `feedback`, `scores`, `status`, `error`. Each text field keeps the 4096 cut.
- `backend/core/service_gateway/optimization/trajectory.py`: keep `MINIBATCH_FEEDBACK_CHAR_CAP`.
- `backend/core/service_gateway/optimization/blackbox/service.py`: `_mean_named_scores` caps the merged feedback.
- `backend/core/service_gateway/optimization/blackbox/tests/test_feedback.py`: event-shape tests.

Frontend (`frontend/src/features/`):
- new `trajectory/components/CaseResult.tsx`.
- `trajectory/lib/extract-events.ts`: `coerceMinibatch` reads the structured fields and keeps failed cases.
- `trajectory/lib/types.ts`: the `MinibatchEntry` type.
- `trajectory/components/TrajectoryDrawer.tsx`: the case grid, `caseShade`, `MinibatchPanel`, `FeedbackBlock`, `ScorerNoteBody`.
- `trajectory/components/ReplayStepDetail.tsx`: `ScoreBlock`.
- `optimizations/components/BlackboxFinalScores.tsx`: `VersionFeedback`.
- delete `trajectory/components/ScorerNotes.tsx` and `trajectory/lib/scorer-note.ts` (and its test).
- `trajectory/lib/replay.ts`: delete `parseNotes`, `scoreTone`, `unitScore` if no user remains.
- `i18n/locales/ui/*.json` at the repo root: failed-state and "Show more" strings.

Not yet: no per-scorer layouts, no configurable thresholds, no HTML drawing of feedback.

Reversible / protected: all UI is reversible. The event shape is stored in `progress_events`, so old rows must still render (decision 3).

Verify:
- `cd backend && .venv/bin/python -m pytest core/service_gateway/optimization/blackbox/tests/test_feedback.py -q`, and ruff on the touched files.
- `cd frontend && npx tsc --noEmit -p .`, ESLint on the touched files, `node --test --experimental-strip-types "src/features/trajectory/**/*.test.ts"`.
- `python3 scripts/generate_i18n.py` and `just check-i18n`.
- Check RTL. Gilad checks the drawer in the desktop app (Cmd+R).

Open questions:
- Gilad: the "Show more" first part size. The default is 40 lines.
