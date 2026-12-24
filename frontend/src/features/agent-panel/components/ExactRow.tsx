"use client";

import * as React from "react";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";

import { ARG_LABELS, CODE_KEYS, hasHebrewLabel } from "../lib/entry-format";
import { exactLeaf, exactParts, exactText } from "../lib/exact-value";
import { ShowMoreButton } from "./ShowMoreButton";

// A long list shows its first items until the reader asks for the rest.
const MAX_ITEMS = 20;
// A longer text can fill its box, so the keyboard must reach the box to scroll it.
const LONG_CHARS = 200;
const TEXT = "text-[0.6875rem]/[1.55]";

/** The name of an argument: in the viewer's words when there are some, and always the name that is sent. */
function Name({ name }: { name: string }) {
  const label = hasHebrewLabel(name) ? ARG_LABELS[name]! : null;
  const same = label?.toLowerCase().replaceAll(" ", "_") === name;
  return (
    <>
      {label}
      {!same && (
        <bdi dir="ltr" className={cn("break-all font-mono", label && "ms-1 opacity-70")}>
          {exactText(name)}
        </bdi>
      )}
    </>
  );
}

function ExactRows({
  entries,
  list,
  labelClassName,
}: {
  entries: Array<[string, unknown]>;
  list: boolean;
  labelClassName: string;
}) {
  const [expanded, setExpanded] = React.useState(false);
  return (
    <dl className="ms-2 space-y-1 border-s border-border/40 ps-2">
      {(expanded ? entries : entries.slice(0, MAX_ITEMS)).map(([key, value]) => (
        <ExactRow
          key={key}
          argKey={key}
          value={value}
          labelClassName={labelClassName}
          position={list}
        />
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
    </dl>
  );
}

/**
 * One argument on an approval card, exactly as the tool gets it: nothing is cut,
 * rounded, left out or put in other words, and hidden characters show as codes.
 *
 * Args:
 *   argKey: The argument's name, or its place in a list.
 *   value: The value.
 *   labelClassName: The label's tone.
 *   position: Whether argKey is a place in a list.
 */
export function ExactRow({
  argKey,
  value,
  labelClassName = "text-muted-foreground/70",
  position = false,
}: {
  argKey: string;
  value: unknown;
  labelClassName?: string;
  position?: boolean;
}) {
  const label = position ? argKey : <Name name={argKey} />;
  const parts = exactParts(value);
  if (parts) {
    return (
      <div className="min-w-0">
        <dt className={cn("mb-1", TEXT, labelClassName)}>{label}</dt>
        <dd className="min-w-0">
          <ExactRows entries={parts} list={Array.isArray(value)} labelClassName={labelClassName} />
        </dd>
      </div>
    );
  }
  const text = exactLeaf(value);
  const isText = typeof value === "string";
  const isCode = isText && !position && CODE_KEYS.has(argKey);
  // Plain text (often Hebrew) keeps its own direction; only code and values that are no text are forced LTR.
  const dir = isText && !isCode ? "auto" : "ltr";
  // Multi-line text reads as a file body even when its key is not a code key (SKY-799).
  if (isText && value && (isCode || value.includes("\n"))) {
    return (
      <div className="min-w-0">
        <dt className={cn("mb-1", TEXT, labelClassName)}>{label}</dt>
        <dd className="min-w-0">
          <pre
            tabIndex={0}
            dir={dir}
            className={cn(
              TEXT,
              "whitespace-pre-wrap break-words font-mono max-h-52 overflow-y-auto rounded-md border border-border/40 bg-background/70 p-2 text-foreground/90",
            )}
          >
            {text}
          </pre>
        </dd>
      </div>
    );
  }
  return (
    <div className="flex items-baseline gap-2 min-w-0">
      <dt className={cn("shrink-0", TEXT, labelClassName)}>{label}</dt>
      <dd
        tabIndex={text.length > LONG_CHARS ? 0 : undefined}
        dir={dir}
        className={cn(
          TEXT,
          "min-w-0 flex-1 whitespace-pre-wrap break-words max-h-36 overflow-y-auto text-foreground/90",
          !isText && "font-mono",
        )}
      >
        {text}
      </dd>
    </div>
  );
}
