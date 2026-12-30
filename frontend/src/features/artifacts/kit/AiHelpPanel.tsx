"use client";

/**
 * The kit's AI-help panel (SKY-1054). A button asks a model, through the
 * bridge's `model.call` and the artifact's budget cap, for values of the
 * current row's controls. The user accepts the suggestion or changes it with
 * the controls; nothing saves until the user accepts.
 */

import * as React from "react";

import { useWait } from "@/shared/hooks/use-wait";
import { msg } from "@/shared/lib/messages";
import { Sparkle } from "@/shared/ui/icons";
import { LoadingState } from "@/shared/ui/loading-state";
import { Bone } from "@/shared/ui/skeleton";
import { Spinner } from "@/shared/ui/spinner";
import { Button } from "@/shared/ui/primitives/button";
import { WaitProgress } from "@/shared/ui/wait-progress";

import type { BridgeErrorCode } from "../lib/bridge-protocol";
import type { KitState } from "./ComponentView";
import { showValue } from "./LabelControls";
import { readSuggestion, type AiHelpNode, type LabelControl } from "./schema";
import type { DatasetRow } from "./use-dataset-rows";

const MAX_TOKENS = 512;
const VALUE_CHARS = 4_000;
const ROW_CHARS = 50_000;
// The bridge refuses a prompt over 100,000 characters (MAX_PROMPT_CHARS in
// artifact_bridge.py). Long label choices can fill most of it, so the row gets
// what is left, and a row with less than MIN_ROW_CHARS of room gets no call.
const MAX_PROMPT_CHARS = 100_000;
const PROMPT_MARGIN = 1_000;
const MIN_ROW_CHARS = 2_000;

function describe(c: LabelControl): string {
  switch (c.control) {
    case "single":
      return `one of ${JSON.stringify(c.options)}`;
    case "multi":
      return `a list with one or more of ${JSON.stringify(c.options)}`;
    case "yes_no":
      return "true or false";
    case "number":
      if (c.min !== undefined && c.max !== undefined) return `a number from ${c.min} to ${c.max}`;
      if (c.min !== undefined) return `a number of at least ${c.min}`;
      if (c.max !== undefined) return `a number of at most ${c.max}`;
      return "a number";
    case "text":
      return "a short text";
  }
}

/**
 * Write the model prompt for one row. The prompt is for the model, so it is not translated.
 *
 * Args:
 *   row: The row.
 *   controls: The controls to fill.
 *   instructions: The agent's extra guidance, if any.
 *   hidden: The controls whose columns the model must not see; by default, `controls`.
 *
 * Returns:
 *   The prompt text, or null when the controls and the guidance leave too little
 *   room for the row under the bridge's limit.
 */
export function suggestionPrompt(
  row: DatasetRow,
  controls: readonly LabelControl[],
  instructions?: string,
  hidden: readonly LabelControl[] = controls,
): string | null {
  const written = new Set([...controls, ...hidden].map((c) => c.column));
  const lines = (rowJson: string) =>
    [
      "Label this dataset row.",
      instructions ? `Guidance: ${instructions}` : "",
      `Row: ${rowJson}`,
      "Answer with one JSON object and nothing else. Its keys:",
      ...controls.map((c) => `- ${JSON.stringify(c.column)}: ${describe(c)}`),
    ]
      .filter(Boolean)
      .join("\n");
  let room = Math.min(ROW_CHARS, MAX_PROMPT_CHARS - PROMPT_MARGIN - lines("{}").length);
  if (room < MIN_ROW_CHARS) return null;
  // Entries, not assignment, so a column named "__proto__" stays a plain key.
  const values: Array<[string, string]> = [];
  for (const [column, value] of Object.entries(row.values)) {
    if (written.has(column)) continue;
    // The name, its quotes, the colon and the comma.
    const name = JSON.stringify(column).length + 2;
    if (name + 2 > room) break;
    const text = typeof value === "string" ? value : JSON.stringify(value ?? null);
    let part = text.slice(0, Math.min(VALUE_CHARS, room - name));
    // JSON escapes make a value longer than its text, so it is cut again until it fits.
    for (
      let over = JSON.stringify(part).length + name - room;
      over > 0;
      over = JSON.stringify(part).length + name - room
    ) {
      part = part.slice(0, Math.max(0, part.length - over));
    }
    values.push([column, part]);
    room -= JSON.stringify(part).length + name;
  }
  return lines(JSON.stringify(Object.fromEntries(values)));
}

/**
 * Say why a model call failed.
 *
 * Args:
 *   code: The bridge's error code.
 *
 * Returns:
 *   One sentence for the panel.
 */
export function modelErrorText(code: BridgeErrorCode): string {
  switch (code) {
    case "budget_needed":
      return msg("artifacts.kit.model.budget_needed");
    case "cap_reached":
      return msg("artifacts.kit.model.cap_reached");
    case "no_credit":
      return msg("artifacts.kit.model.no_credit");
    case "rate_limited":
      return msg("artifacts.kit.model.busy");
    default:
      return msg("artifacts.kit.model.failed");
  }
}

type Help =
  | { state: "idle" }
  | { state: "asking"; rowId: number; startedAt: number }
  | { state: "error"; rowId: number; code: BridgeErrorCode }
  | { state: "too_large"; rowId: number }
  | { state: "empty"; rowId: number }
  | { state: "suggested"; rowId: number; values: Record<string, unknown> };

/**
 * Show the AI help for the current row.
 *
 * Args:
 *   node: The panel's description.
 *   kit: The view's state.
 */
export function AiHelpPanel({ node, kit }: { node: AiHelpNode; kit: KitState }) {
  const [help, setHelp] = React.useState<Help>({ state: "idle" });
  // Only the latest question's answer shows; an older one that comes late is dropped.
  const asked = React.useRef(0);
  const row = kit.current;
  const wait = useWait({
    key: `artifact-ai-help:${node.model}`,
    active: help.state === "asking" && help.rowId === row?.id,
    // A return to the row shows the question's whole time.
    startedAt: help.state === "asking" ? help.startedAt : null,
    // An answer ended the wait; an error or another row did not.
    failed: help.state !== "suggested" && help.state !== "empty",
  });
  if (!row) return null;
  // A suggestion belongs to its row; another row starts fresh.
  const now: Help = help.state !== "idle" && help.rowId !== row.id ? { state: "idle" } : help;

  const ask = async () => {
    const rowId = row.id;
    const id = ++asked.current;
    const prompt = suggestionPrompt(row, kit.view.controls, node.instructions);
    if (prompt === null) return setHelp({ state: "too_large", rowId });
    setHelp({ state: "asking", rowId, startedAt: Date.now() });
    const answer = await kit.callModel(node.model, prompt, MAX_TOKENS);
    if (id !== asked.current) return;
    if (!answer.ok) return setHelp({ state: "error", rowId, code: answer.code });
    const values = readSuggestion(answer.text, kit.view.controls);
    setHelp(
      Object.keys(values).length
        ? { state: "suggested", rowId, values }
        : { state: "empty", rowId },
    );
  };

  return (
    <section
      aria-label={msg("artifacts.kit.ai.title")}
      className="flex flex-col gap-2 rounded-lg border p-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm! font-medium!">{msg("artifacts.kit.ai.title")}</h3>
        {/* aria-disabled, not disabled: a disabled button drops the focus out of the view, and its keys stop. */}
        <Button
          type="button"
          variant="outline"
          size="xs"
          aria-disabled={now.state === "asking" || undefined}
          className="aria-disabled:opacity-50"
          onClick={() => now.state !== "asking" && void ask()}
        >
          {now.state === "asking" ? (
            <Spinner name="artifact-ai-help" idle={<Sparkle aria-hidden />} />
          ) : (
            <Sparkle aria-hidden />
          )}
          {msg("artifacts.kit.ai.suggest")}
        </Button>
      </div>
      {now.state === "asking" && !wait && (
        <LoadingState
          wait={null}
          srLabel={msg("artifacts.kit.ai.asking")}
          skeleton={
            <div className="flex flex-col gap-2">
              <div className="flex flex-col gap-1">
                {kit.view.controls.map((c) => (
                  <div key={c.column} className="flex h-5 items-center gap-2">
                    <Bone className="h-3.5 w-20" />
                    <Bone className="h-3.5 w-16" />
                  </div>
                ))}
              </div>
              <div className="flex gap-2">
                <Bone className="h-6 w-16" />
                <Bone className="h-6 w-16" />
              </div>
            </div>
          }
        />
      )}
      <WaitProgress wait={wait} label={msg("artifacts.kit.ai.asking")} />
      {now.state === "error" && (
        <p role="alert" className="text-xs text-destructive">
          {modelErrorText(now.code)}
        </p>
      )}
      {now.state === "too_large" && (
        <p role="alert" className="text-xs text-destructive">
          {msg("artifacts.kit.model.too_large")}
        </p>
      )}
      {now.state === "empty" && (
        <p className="text-xs text-muted-foreground">{msg("artifacts.kit.ai.empty")}</p>
      )}
      {now.state === "suggested" && (
        <div className="flex flex-col gap-2">
          <dl className="flex flex-col gap-1 text-sm">
            {Object.entries(now.values).map(([column, value]) => (
              <div key={column} className="flex flex-wrap gap-2">
                <dt dir="auto" className="text-muted-foreground">
                  {kit.view.controls.find((c) => c.column === column)?.label ?? column}
                </dt>
                <dd dir="auto" className="font-medium">
                  {showValue(value)}
                </dd>
              </div>
            ))}
          </dl>
          <div className="flex gap-2">
            <Button
              type="button"
              size="xs"
              onClick={() => {
                kit.setValues(now.values);
                setHelp({ state: "idle" });
                kit.focusView();
              }}
            >
              {msg("artifacts.kit.ai.accept")}
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="xs"
              onClick={() => {
                setHelp({ state: "idle" });
                kit.focusView();
              }}
            >
              {msg("shared.dismiss")}
            </Button>
          </div>
        </div>
      )}
    </section>
  );
}
