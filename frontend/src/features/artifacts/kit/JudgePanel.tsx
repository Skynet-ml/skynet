"use client";

/**
 * The kit's judge panel (SKY-1054). The user edits a judge prompt and tests
 * it on a sample of rows that already have a label, through the bridge's
 * `model.call`. The panel shows how often the judge agrees with the user's
 * labels. "Run on all rows" needs background jobs (SKY-1053), so the panel
 * does not offer it yet.
 */

import * as React from "react";

import { useWait } from "@/shared/hooks/use-wait";
import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { Button } from "@/shared/ui/primitives/button";
import { Textarea } from "@/shared/ui/primitives/textarea";

import type { BridgeErrorCode } from "../lib/bridge-protocol";
import { modelErrorText, suggestionPrompt } from "./AiHelpPanel";
import type { KitState } from "./ComponentView";
import { coerce, readSuggestion, type JudgeNode, type LabelControl } from "./schema";
import type { DatasetRow } from "./use-dataset-rows";
import { Spinner } from "@/shared/ui/spinner";
import { WaitProgress } from "@/shared/ui/wait-progress";

const MAX_TOKENS = 256;

/**
 * Say whether two values of one control are the same label.
 *
 * Args:
 *   a: The first value.
 *   b: The second value.
 *   c: The control.
 *
 * Returns:
 *   True when both fit the control and match; a multi choice ignores the order.
 */
function sameLabel(a: unknown, b: unknown, c: LabelControl): boolean {
  const x = coerce(a, c);
  const y = coerce(b, c);
  if (x === undefined || y === undefined) return false;
  if (c.control === "text") return String(x).trim().toLocaleLowerCase() === String(y).trim().toLocaleLowerCase();
  return JSON.stringify(x) === JSON.stringify(y);
}

/**
 * Pick up to `size` rows at random.
 *
 * Args:
 *   rows: The rows to pick from.
 *   size: The sample size.
 *
 * Returns:
 *   The sample.
 */
function sample(rows: readonly DatasetRow[], size: number): DatasetRow[] {
  const copy = [...rows];
  for (let i = copy.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [copy[i], copy[j]] = [copy[j]!, copy[i]!];
  }
  return copy.slice(0, size);
}

type Test =
  | { state: "idle" }
  | { state: "running"; done: number; total: number }
  | { state: "error"; code: BridgeErrorCode }
  | { state: "too_large" }
  | { state: "done"; agreed: number; total: number };

/**
 * Show the judge prompt and its test.
 *
 * Args:
 *   node: The panel's description.
 *   kit: The view's state.
 */
export function JudgePanel({ node, kit }: { node: JudgeNode; kit: KitState }) {
  const saved = node.prompt ?? msg("artifacts.kit.judge.default_prompt");
  // The agent can save a new prompt while the panel is open. The panel takes it
  // unless the user edited the prompt; the user's text is never lost.
  const [base, setBase] = React.useState(saved);
  const [prompt, setPrompt] = React.useState(saved);
  if (base !== saved) {
    setBase(saved);
    if (prompt === base) setPrompt(saved);
  }
  const [test, setTest] = React.useState<Test>({ state: "idle" });
  const promptId = React.useId();
  const control = kit.view.controls.find((c) => c.column === kit.view.label_column);
  const labeled = kit.data.rows.filter(kit.isLabeled);
  // Each model call costs money, so a closed panel makes no more calls.
  const live = React.useRef(true);
  React.useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);

  const run = async () => {
    if (!control) return;
    const rows = sample(labeled, node.sample_size);
    let agreed = 0;
    for (let i = 0; i < rows.length; i++) {
      setTest({ state: "running", done: i, total: rows.length });
      const row = rows[i]!;
      const text = suggestionPrompt(row, [control], prompt, kit.view.controls);
      // The row's part has its own cap, so only the prompt and the controls make it too
      // large: the first row finds that before any paid call.
      if (text === null) return setTest({ state: "too_large" });
      const answer = await kit.callModel(node.model, text, MAX_TOKENS);
      if (!live.current) return;
      if (!answer.ok) return setTest({ state: "error", code: answer.code });
      const judged = readSuggestion(answer.text, [control])[control.column];
      if (sameLabel(judged, kit.valueOf(row, control.column), control)) agreed += 1;
    }
    setTest({ state: "done", agreed, total: rows.length });
  };

  const running = test.state === "running";
  const wait = useWait({
    key: "artifact-judge",
    active: running,
    failed: test.state !== "done",
    measured: running ? test : null,
  });
  const blocked = running || !control || labeled.length === 0 || !prompt.trim();
  return (
    <section aria-label={msg("artifacts.kit.judge.title")} className="flex flex-col gap-2 rounded-lg border p-3">
      <h3 className="text-sm! font-medium!">{msg("artifacts.kit.judge.title")}</h3>
      <label htmlFor={promptId} className="text-xs text-muted-foreground">
        {msg("artifacts.kit.judge.prompt")}
      </label>
      <Textarea
        id={promptId}
        dir="auto"
        rows={4}
        value={prompt}
        maxLength={20_000}
        // Read-only, not disabled: a disabled field drops the focus out of the view.
        readOnly={running}
        onChange={(event) => setPrompt(event.target.value)}
      />
      <div className="flex flex-wrap items-center gap-2">
        <Button
          type="button"
          variant="outline"
          size="xs"
          aria-disabled={blocked || undefined}
          className="aria-disabled:opacity-50"
          onClick={() => !blocked && void run()}
        >
          {running && <Spinner now />}
          {formatMsg("artifacts.kit.judge.test", { n: Math.min(node.sample_size, labeled.length) })}
        </Button>
        {/* "Run on all rows" comes with background jobs (SKY-1053). */}
      </div>
      {labeled.length === 0 && <p className="text-xs text-muted-foreground">{msg("artifacts.kit.judge.need_labels")}</p>}
      {test.state === "running" && (
        <WaitProgress
          wait={wait}
          label={formatMsg("artifacts.kit.judge.running", { done: test.done, total: test.total })}
        />
      )}
      <div aria-live="polite" className="text-xs tabular-nums">
        {test.state === "running" && (
          // The progress line shows the same words, so then only screen readers get this one.
          <p className={cn("text-muted-foreground", wait && "sr-only")}>
            {formatMsg("artifacts.kit.judge.running", { done: test.done, total: test.total })}
          </p>
        )}
        {test.state === "done" && test.total > 0 && (
          <p className="text-sm font-medium">
            {formatMsg("artifacts.kit.judge.agreement", {
              percent: Math.round((test.agreed / test.total) * 100),
              agreed: test.agreed,
              total: test.total,
            })}
          </p>
        )}
        {test.state === "too_large" && (
          <p role="alert" className="text-destructive">
            {msg("artifacts.kit.model.too_large")}
          </p>
        )}
        {test.state === "error" && (
          <p role="alert" className="text-destructive">
            {modelErrorText(test.code)}
          </p>
        )}
      </div>
    </section>
  );
}
