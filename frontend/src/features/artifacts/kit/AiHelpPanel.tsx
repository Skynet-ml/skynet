"use client";

/**
 * The kit's AI-help panel (SKY-1054). A button asks a model, through the
 * bridge's `model.call` and the artifact's budget cap, for values of the
 * current row's controls. The user accepts the suggestion or changes it with
 * the controls; nothing saves until the user accepts.
 */

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { CircleNotch, Sparkle } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";

import type { BridgeErrorCode } from "../lib/bridge-protocol";
import type { KitState } from "./ComponentView";
import { readSuggestion, type AiHelpNode, type LabelControl } from "./schema";
import type { DatasetRow } from "./use-dataset-rows";

const MAX_TOKENS = 512;
const VALUE_CHARS = 4_000;
// The bridge refuses a prompt over 100,000 characters. The row (counted as JSON,
// so the last value can go over by its escapes) and the guidance (up to 20,000) stay under it.
const ROW_CHARS = 50_000;

function describe(c: LabelControl): string {
  switch (c.control) {
    case "single":
      return `one of ${JSON.stringify(c.options)}`;
    case "multi":
      return `a list with one or more of ${JSON.stringify(c.options)}`;
    case "yes_no":
      return "true or false";
    case "number":
      return c.min !== undefined && c.max !== undefined ? `a number from ${c.min} to ${c.max}` : "a number";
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
 *   The prompt text.
 */
export function suggestionPrompt(
  row: DatasetRow,
  controls: readonly LabelControl[],
  instructions?: string,
  hidden: readonly LabelControl[] = controls,
): string {
  const written = new Set([...controls, ...hidden].map((c) => c.column));
  let room = ROW_CHARS;
  // Entries, not assignment, so a column named "__proto__" stays a plain key.
  const values: Array<[string, string]> = [];
  for (const [column, value] of Object.entries(row.values)) {
    if (written.has(column) || room <= 0) continue;
    const text = typeof value === "string" ? value : JSON.stringify(value ?? null);
    const part = text.slice(0, Math.min(VALUE_CHARS, room));
    values.push([column, part]);
    room -= JSON.stringify(part).length + JSON.stringify(column).length + 2;
  }
  return [
    "Label this dataset row.",
    instructions ? `Guidance: ${instructions}` : "",
    `Row: ${JSON.stringify(Object.fromEntries(values))}`,
    "Answer with one JSON object and nothing else. Its keys:",
    ...controls.map((c) => `- ${JSON.stringify(c.column)}: ${describe(c)}`),
  ]
    .filter(Boolean)
    .join("\n");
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

function show(value: unknown): string {
  if (value === true) return msg("artifacts.kit.yes");
  if (value === false) return msg("artifacts.kit.no");
  if (Array.isArray(value)) return value.join(", ");
  return String(value);
}

type Help =
  | { state: "idle" }
  | { state: "asking"; rowId: number }
  | { state: "error"; rowId: number; code: BridgeErrorCode }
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
  if (!row) return null;
  // A suggestion belongs to its row; another row starts fresh.
  const now: Help = help.state !== "idle" && help.rowId !== row.id ? { state: "idle" } : help;

  const ask = async () => {
    const rowId = row.id;
    const id = ++asked.current;
    setHelp({ state: "asking", rowId });
    const answer = await kit.callModel(node.model, suggestionPrompt(row, kit.view.controls, node.instructions), MAX_TOKENS);
    if (id !== asked.current) return;
    if (!answer.ok) return setHelp({ state: "error", rowId, code: answer.code });
    const values = readSuggestion(answer.text, kit.view.controls);
    setHelp(Object.keys(values).length ? { state: "suggested", rowId, values } : { state: "empty", rowId });
  };

  return (
    <section aria-label={msg("artifacts.kit.ai.title")} className="flex flex-col gap-2 rounded-lg border p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-medium">{msg("artifacts.kit.ai.title")}</h3>
        <Button type="button" variant="outline" size="xs" disabled={now.state === "asking"} onClick={() => void ask()}>
          {now.state === "asking" ? (
            <CircleNotch className="animate-spin" aria-hidden />
          ) : (
            <Sparkle aria-hidden />
          )}
          {msg("artifacts.kit.ai.suggest")}
        </Button>
      </div>
      {now.state === "error" && (
        <p role="alert" className="text-xs text-destructive">
          {modelErrorText(now.code)}
        </p>
      )}
      {now.state === "empty" && <p className="text-xs text-muted-foreground">{msg("artifacts.kit.ai.empty")}</p>}
      {now.state === "suggested" && (
        <div className="flex flex-col gap-2">
          <dl className="flex flex-col gap-1 text-sm">
            {Object.entries(now.values).map(([column, value]) => (
              <div key={column} className="flex flex-wrap gap-2">
                <dt dir="auto" className="text-muted-foreground">
                  {kit.view.controls.find((c) => c.column === column)?.label ?? column}
                </dt>
                <dd dir="auto" className="font-medium">
                  {show(value)}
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
              }}
            >
              {msg("artifacts.kit.ai.accept")}
            </Button>
            <Button type="button" variant="ghost" size="xs" onClick={() => setHelp({ state: "idle" })}>
              {msg("artifacts.kit.ai.dismiss")}
            </Button>
          </div>
        </div>
      )}
    </section>
  );
}
