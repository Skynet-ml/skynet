"use client";

/**
 * The kit's label controls (SKY-1054): single choice, multi choice, free
 * text, number and yes or no, each on its own column. A choice saves at
 * once; typed text saves when the field loses focus or on Enter. A failed
 * save shows its error on the row and keeps the value for a retry. On a
 * phone-width pane the controls stick to the bottom, in reach of the thumb.
 */

import * as React from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import { getActiveDir, getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import { CaretLeft, CaretRight, Warning } from "@/shared/ui/icons";
import { Bone } from "@/shared/ui/skeleton";
import { Spinner } from "@/shared/ui/spinner";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";

import type { BridgeErrorCode } from "../lib/bridge-protocol";
import type { KitState } from "./ComponentView";
import { coerce, listOf, type LabelControl, type LabelControlsNode } from "./schema";

/**
 * Turn the typed text of a text or number control into the value to save.
 *
 * Args:
 *   text: The typed text.
 *   c: The control.
 *
 * Returns:
 *   The value, null to clear the cell, or undefined when the text is not valid.
 */
export function parseDraft(text: string, c: LabelControl): unknown {
  if (!text.trim()) return null;
  if (c.control === "text") return text;
  // A phone's decimal keypad types a comma where the locale's decimal mark is one, so "0,8"
  // is 0.8 there. Elsewhere a comma groups thousands, so "1,000" stays as typed and is invalid.
  const mark = new Intl.NumberFormat(getActiveIntlLocale()).formatToParts(1.1).find((p) => p.type === "decimal")?.value;
  const trimmed = text.trim();
  return coerce(mark === "," ? trimmed.replace(/^([-+]?\d*),(\d+)$/, "$1.$2") : trimmed, c);
}

function shown(value: unknown): string {
  if (value === undefined || value === null) return "";
  return typeof value === "string" ? value : String(value);
}

/**
 * Show a label value as text for the user.
 *
 * Args:
 *   value: The value.
 *
 * Returns:
 *   Yes or No for a boolean, a list joined by commas, "Empty" for no value.
 */
export function showValue(value: unknown): string {
  if (value === true) return msg("artifacts.kit.yes");
  if (value === false) return msg("artifacts.kit.no");
  if (value === undefined || value === null || value === "") return msg("artifacts.kit.row.empty_cell");
  if (Array.isArray(value)) return value.join(", ");
  return String(value);
}

/**
 * Show a row's unsaved values, with each column's name when there is more than one.
 *
 * Args:
 *   values: The unsaved values, by column.
 *   kit: The view's state, for the controls' names.
 *
 * Returns:
 *   The text for the row's notice.
 */
function unsavedText(values: Readonly<Record<string, unknown>>, kit: KitState): string {
  const entries = Object.entries(values);
  if (entries.length === 1) return showValue(entries[0]![1]);
  return entries
    .map(([column, value]) => {
      const c = kit.view.controls.find((control) => control.column === column);
      return `${c?.label ?? column}: ${showValue(value)}`;
    })
    .join("; ");
}

/**
 * Say why a save failed.
 *
 * Args:
 *   code: The bridge's error code.
 *
 * Returns:
 *   One sentence for the row.
 */
function saveErrorText(code: BridgeErrorCode | undefined): string {
  if (code === "conflict") return msg("artifacts.kit.save.conflict");
  if (code === "rate_limited") return msg("artifacts.kit.save.busy");
  if (code === "not_found") return msg("artifacts.kit.save.gone");
  return msg("artifacts.kit.save.failed");
}

function Choice({
  pressed,
  hint,
  onClick,
  children,
}: {
  pressed: boolean;
  hint?: number;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <Button
      type="button"
      variant={pressed ? "default" : "outline"}
      size="sm"
      aria-pressed={pressed}
      onClick={onClick}
      className="max-w-full min-w-0"
    >
      {hint !== undefined && hint <= 9 && (
        <kbd aria-hidden className="text-[0.65rem] opacity-60">
          {hint}
        </kbd>
      )}
      <span dir="auto" className="truncate">
        {children}
      </span>
    </Button>
  );
}

function ControlField({ c, kit, keyed }: { c: LabelControl; kit: KitState; keyed: boolean }) {
  const row = kit.current!;
  const value = kit.valueOf(row, c.column);
  const name = c.label ?? c.column;
  const labelId = React.useId();
  const errorId = React.useId();

  if (c.control === "single" || c.control === "multi" || c.control === "yes_no") {
    // The controls read a cell as the judge and the progress do, so a saved "yes"
    // shows as Yes and a multi cell saved as one value keeps it on a new pick.
    const flag = c.control === "yes_no" ? coerce(value, c) : undefined;
    const list = listOf(value);
    const choices: Array<{ key: string; label: string; picked: boolean; next: unknown }> =
      c.control === "yes_no"
        ? [
            { key: "yes", label: msg("artifacts.kit.yes"), picked: flag === true, next: flag === true ? null : true },
            { key: "no", label: msg("artifacts.kit.no"), picked: flag === false, next: flag === false ? null : false },
          ]
        : (c.options ?? []).map((option) => {
            const picked = c.control === "single" ? value === option : list.includes(option);
            const next =
              c.control === "single"
                ? picked
                  ? null
                  : option
                : picked
                  ? list.filter((o) => o !== option)
                  : [...list, option];
            return { key: option, label: option, picked, next };
          });
    return (
      <div className="flex min-w-0 flex-col gap-1.5">
        <span id={labelId} dir="auto" className="text-xs font-medium text-muted-foreground">
          {name}
        </span>
        <div role="group" aria-labelledby={labelId} className="flex flex-wrap gap-1.5">
          {choices.map((choice, i) => (
            <Choice
              key={choice.key}
              pressed={choice.picked}
              hint={keyed ? i + 1 : undefined}
              onClick={() => {
                const next = Array.isArray(choice.next) && choice.next.length === 0 ? null : choice.next;
                kit.setValues({ [c.column]: next });
              }}
            >
              {choice.label}
            </Choice>
          ))}
        </div>
      </div>
    );
  }

  const draft = Object.hasOwn(kit.drafts, c.column) ? kit.drafts[c.column] : undefined;
  const text = draft ?? shown(value);
  const invalid = draft !== undefined && parseDraft(draft, c) === undefined;
  const reason = invalid && c.control === "number";
  return (
    <label className="flex min-w-0 flex-col gap-1.5">
      <span dir="auto" className="text-xs font-medium text-muted-foreground">
        {name}
      </span>
      <Input
        dir="auto"
        // A text field, not type="number": a number field reports partial input
        // such as "-" as empty, which would clear the saved value.
        type="text"
        inputMode={c.control === "number" ? "decimal" : undefined}
        value={text}
        aria-invalid={invalid || undefined}
        aria-describedby={reason ? errorId : undefined}
        onChange={(event) => kit.setDraft(c.column, event.target.value)}
        onBlur={() => kit.commitDraft(c.column)}
        onKeyDown={(event) => {
          if (event.key !== "Enter" || event.nativeEvent.isComposing) return;
          event.preventDefault();
          kit.confirm();
        }}
      />
      {reason && (
        <span id={errorId} className="text-xs text-destructive">
          {/* The limits can be years, so they get no digit groups. */}
          {c.min !== undefined && c.max !== undefined
            ? formatMsg("artifacts.kit.number_range", { min: c.min, max: String(c.max) })
            : c.min !== undefined
              ? formatMsg("artifacts.kit.number_min", { min: c.min })
              : c.max !== undefined
                ? formatMsg("artifacts.kit.number_max", { max: String(c.max) })
                : msg("artifacts.kit.number_invalid")}
        </span>
      )}
    </label>
  );
}

/**
 * Show the label controls of the current row, its save state and the row moves.
 *
 * Args:
 *   node: The controls' description.
 *   kit: The view's state.
 */
export function LabelControls({ node, kit }: { node: LabelControlsNode; kit: KitState }) {
  const errorId = React.useId();
  const row = kit.current;
  if (!row) return null;
  const save = kit.data.saves[row.id];
  const keyed = kit.view.controls.find((c) => c.control !== "text" && c.control !== "number");
  const rtl = getActiveDir() === "rtl";
  const Prev = rtl ? CaretRight : CaretLeft;
  const Next = rtl ? CaretLeft : CaretRight;
  return (
    <section
      aria-label={msg("artifacts.kit.controls.title")}
      className={cn(
        "flex flex-col gap-3 rounded-lg border bg-background p-3",
        "@max-md:sticky @max-md:bottom-0 @max-md:z-10 @max-md:shadow-md",
      )}
    >
      {node.controls.map((c) => (
        <ControlField key={c.column} c={c} kit={kit} keyed={keyed === c} />
      ))}
      {save && (
        <p role={save.status === "error" ? "alert" : "status"} className="flex flex-wrap items-center gap-2 text-xs">
          {save.status === "saving" ? (
            <>
              <Spinner
                name="artifact-label-save"
                idle={<Bone className="size-3.5 rounded-sm" />}
                className="size-3.5 text-muted-foreground"
              />
              <span className="text-muted-foreground">{msg("artifacts.kit.save.saving")}</span>
            </>
          ) : save.code === "conflict" ? (
            <>
              <Warning className="size-3.5 text-destructive" aria-hidden />
              <span id={errorId} className="text-destructive">
                {saveErrorText(save.code)}
              </span>
              <span id={`${errorId}-mine`} dir="auto" className="text-muted-foreground">
                {formatMsg("artifacts.kit.save.conflict_mine", { value: unsavedText(save.values, kit) })}
              </span>
              <Button
                type="button"
                variant="outline"
                size="xs"
                aria-describedby={`${errorId} ${errorId}-mine`}
                onClick={() => {
                  kit.data.retry(row.id);
                  kit.focusView();
                }}
              >
                {msg("artifacts.kit.save.keep_mine")}
              </Button>
              <Button
                type="button"
                variant="ghost"
                size="xs"
                aria-describedby={`${errorId} ${errorId}-mine`}
                onClick={() => {
                  kit.data.discard(row.id);
                  kit.focusView();
                }}
              >
                {msg("artifacts.kit.save.keep_theirs")}
              </Button>
            </>
          ) : (
            <>
              <Warning className="size-3.5 text-destructive" aria-hidden />
              <span id={errorId} className="text-destructive">
                {saveErrorText(save.code)}
              </span>
              {save.code === "not_found" ? (
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  aria-describedby={errorId}
                  onClick={() => {
                    kit.data.discard(row.id);
                    kit.focusView();
                  }}
                >
                  {msg("shared.dismiss")}
                </Button>
              ) : (
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  aria-describedby={errorId}
                  onClick={() => {
                    kit.data.retry(row.id);
                    kit.focusView();
                  }}
                >
                  {msg("artifacts.retry")}
                </Button>
              )}
            </>
          )}
        </p>
      )}
      {/* aria-disabled, not disabled: a disabled button drops the focus out of the view, and its keys stop. */}
      <div className="flex items-center justify-between gap-2">
        <Button
          type="button"
          variant="ghost"
          size="sm"
          aria-disabled={kit.position <= 0 || undefined}
          className="aria-disabled:opacity-50"
          onClick={() => kit.move(-1)}
        >
          <Prev aria-hidden />
          {msg("artifacts.kit.previous")}
        </Button>
        <Button type="button" variant="secondary" size="sm" onClick={kit.confirm}>
          {msg("artifacts.kit.confirm")}
        </Button>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          aria-disabled={kit.position >= kit.visible.length - 1 || undefined}
          className="aria-disabled:opacity-50"
          onClick={() => kit.move(1)}
        >
          {msg("artifacts.kit.next")}
          <Next aria-hidden />
        </Button>
      </div>
    </section>
  );
}
