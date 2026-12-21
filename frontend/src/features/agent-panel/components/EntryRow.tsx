"use client";

import * as React from "react";
import { OutcomeChip } from "@/shared/ui/outcome-chip";
import { msg } from "@/shared/lib/messages";

import { cn } from "@/shared/lib/utils";

import {
  ARG_LABELS,
  CODE_KEYS,
  UUID_RE,
  formatValue,
  hasHebrewLabel,
  isPlainObject,
} from "../lib/entry-format";
import { ShowMoreButton } from "./NativeToolBody";

function BooleanChip({ value }: { value: boolean }) {
  return (
    <OutcomeChip tone={value ? "pass" : "neutral"}>
      <span
        className="inline-block size-1.5 rounded-full bg-current opacity-70"
        aria-hidden="true"
      />
      {value
        ? msg("auto.features.agent.panel.lib.entry.row.literal.52")
        : msg("auto.features.agent.panel.lib.entry.row.literal.53")}
    </OutcomeChip>
  );
}

// A long list shows its first items until the reader asks for the rest.
const MAX_ITEMS = 20;

/** One EntryRow for each entry: the first MAX_ITEMS, with a control for the rest. */
export function FoldedRows({
  entries,
  labelClassName,
}: {
  entries: Array<[string, unknown]>;
  labelClassName?: string;
}) {
  const [expanded, setExpanded] = React.useState(false);
  const shown = expanded ? entries : entries.slice(0, MAX_ITEMS);
  return (
    <>
      {shown.map(([k, v]) => (
        <EntryRow key={k} argKey={k} value={v} labelClassName={labelClassName} />
      ))}
      {entries.length > MAX_ITEMS && (
        <div className="flex">
          <ShowMoreButton
            expanded={expanded}
            label={msg("shared.agent.show_more")}
            onClick={() => setExpanded((v) => !v)}
          />
        </div>
      )}
    </>
  );
}

/** A labeled, indented sub-list: one EntryRow for each key, at any depth. */
function NestedRows({
  label,
  labelClass,
  labelDir,
  entries,
  labelClassName,
}: {
  label: string;
  labelClass: string;
  labelDir: "ltr" | undefined;
  entries: Array<[string, unknown]>;
  labelClassName: string;
}) {
  return (
    <div className="min-w-0">
      <dt className={labelClass} dir={labelDir}>
        {label}
      </dt>
      <dd>
        <dl className="ms-2 space-y-1 border-s border-border/40 ps-2">
          <FoldedRows entries={entries} labelClassName={labelClassName} />
        </dl>
      </dd>
    </div>
  );
}

interface EntryRowProps {
  argKey: string;
  value: unknown;
  /** Tailwind classes applied to the dt label (muted tone). */
  labelClassName?: string;
}

/**
 * One row inside an argument / result list. Handles three shapes:
 * code blocks (fenced <pre> with LTR bypass), nested objects (indented
 * sub-list), and scalar values (inline, wrapped). Shared by both the
 * pending approval card and the completed tool-call disclosure.
 */
export function EntryRow({
  argKey,
  value,
  labelClassName = "text-muted-foreground/70",
}: EntryRowProps) {
  const hebrewLabel = hasHebrewLabel(argKey);
  const label = ARG_LABELS[argKey] ?? argKey;
  const labelDir = hebrewLabel ? undefined : "ltr";
  const labelFont = hebrewLabel ? "" : "font-mono";
  const labelBase = cn("text-[0.6875rem]/[1.55]", labelFont, labelClassName);
  const valueClasses = "text-foreground/90 text-[0.6875rem]/[1.55]";

  // Multi-line text reads as a file body even when its key is not a code key (SKY-799).
  if (typeof value === "string" && value.length > 0 && (CODE_KEYS.has(argKey) || value.includes("\n"))) {
    return (
      <div className="min-w-0">
        <dt className={cn("mb-1", labelBase)} dir={labelDir}>
          {label}
        </dt>
        <pre
          className="whitespace-pre-wrap break-words font-mono text-[0.6875rem]/[1.55] max-h-52 overflow-y-auto rounded-md border border-border/40 bg-background/70 p-2 text-foreground/90"
          // Plain multi-line text (often Hebrew) keeps its own direction; only code is forced LTR.
          dir={CODE_KEYS.has(argKey) ? "ltr" : "auto"}
        >
          {value}
        </pre>
      </div>
    );
  }

  if (isPlainObject(value)) {
    const objEntries = Object.entries(value);
    if (objEntries.length === 0) {
      return (
        <div className="flex items-baseline gap-2 min-w-0">
          <dt className={cn("shrink-0", labelBase)} dir={labelDir}>
            {label}
          </dt>
          <dd className="min-w-0 flex-1 truncate text-[0.6875rem]/[1.55] text-muted-foreground/60">
            —
          </dd>
        </div>
      );
    }
    return <NestedRows label={label} labelClass={cn("mb-1", labelBase)} labelDir={labelDir} entries={objEntries} labelClassName={labelClassName} />;
  }

  // A list of records reads as numbered nested rows, never as a JSON blob.
  if (Array.isArray(value) && value.some((x) => isPlainObject(x) || Array.isArray(x))) {
    return (
      <NestedRows
        label={label}
        labelClass={cn("mb-1", labelBase)}
        labelDir={labelDir}
        entries={value.map((x, i) => [`${i + 1}`, x] as [string, unknown])}
        labelClassName={labelClassName}
      />
    );
  }

  if (typeof value === "boolean") {
    return (
      <div className="flex items-baseline gap-2 min-w-0">
        <dt className={cn("shrink-0", labelBase)} dir={labelDir}>
          {label}
        </dt>
        <dd className="min-w-0 flex-1">
          <BooleanChip value={value} />
        </dd>
      </div>
    );
  }

  const isArray = Array.isArray(value);
  const isUuid = typeof value === "string" && UUID_RE.test(value);
  const isNumber = typeof value === "number";
  const hasUuidItems = isArray && value.some((x) => typeof x === "string" && UUID_RE.test(x));
  const isEmpty = value == null || value === "";
  const useMono = isArray || isUuid || isNumber;
  return (
    <div className="flex items-baseline gap-2 min-w-0">
      <dt className={cn("shrink-0", labelBase)} dir={labelDir}>
        {label}
      </dt>
      <dd
        className={cn(
          valueClasses,
          // A value wraps, never cuts: an approval shows all it asks for. A long one scrolls.
          "min-w-0 flex-1 whitespace-pre-wrap break-words max-h-36 overflow-y-auto",
          useMono && "font-mono",
          isEmpty && "text-muted-foreground/60",
        )}
        dir={isUuid || hasUuidItems ? "ltr" : "auto"}
      >
        {formatValue(value)}
      </dd>
    </div>
  );
}
