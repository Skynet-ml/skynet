"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { useCopyToClipboard } from "@/shared/ui/copy-button";
import { Badge } from "@/shared/ui/primitives/badge";
import { Button } from "@/shared/ui/primitives/button";
import { ProgressBar } from "@/shared/ui/progress-bar";

import { parseUiBlock, uiText, type UiElement, type UiNode } from "./ui-block";

/**
 * What a ui block's button may do. Only a chat that provides it draws ui blocks.
 *
 * `busy` is true while a reply streams: a send then would stop that reply.
 * `conversationId` names the chat's own sandbox domain for its charts.
 */
export interface UiActions {
  send: (text: string) => void;
  busy: boolean;
  conversationId?: string | null;
}

export const UiActionsContext = React.createContext<UiActions | null>(null);

// A button in a block that still streams may hold half its message.
const OpenContext = React.createContext(false);

const TONE_CLASS: Record<string, string> = {
  muted: "text-muted-foreground",
  success: "text-[var(--success)]",
  warning: "text-[var(--warning)]",
  danger: "text-destructive",
};

/** A number from an attribute, or `fallback` when it does not parse. */
function num(value: string | undefined, fallback: number): number {
  const parsed = Number(value);
  return value !== undefined && Number.isFinite(parsed) ? parsed : fallback;
}

/**
 * Draw `nodes`; each key is its index, so a node keeps its state while later ones stream in.
 *
 * With `only`, the parent is a table, row or list: it draws just those child tags.
 */
function Nodes({ nodes, only }: { nodes: readonly UiNode[]; only?: readonly string[] }) {
  return nodes.map((node, i) =>
    only && (node.kind === "text" || !only.includes(node.tag)) ? null : (
      <UiNodeView key={i} node={node} inPlace={only !== undefined} />
    ),
  );
}

// Screen readers get the shown share in percent and the written value, so a 0.82 of 1 score is
// not rounded to 1. With no label, the written value names the bar.
function UiProgress({ label, value, max }: { label?: string; value?: string; max?: string }) {
  const labelId = React.useId();
  const valueId = React.useId();
  const top = num(max, 100);
  const pct = top > 0 ? Math.round(Math.max(0, Math.min(1, num(value, 0) / top)) * 100) : 0;
  return (
    <div className="flex min-w-40 flex-1 flex-col gap-1">
      <div className="flex justify-between gap-2 text-xs text-muted-foreground">
        <span id={labelId} dir="auto">
          {label}
        </span>
        <span id={valueId} className="tabular-nums">
          {value}
        </span>
      </div>
      <ProgressBar
        value={pct}
        aria-valuenow={pct}
        aria-valuetext={value}
        aria-labelledby={label ? labelId : valueId}
      />
    </div>
  );
}

// A long label wraps, so the whole text that the button sends or copies stays in view.
const BUTTON_CLASS = "h-auto min-h-8 py-1.5 max-w-full whitespace-normal break-words text-start";

// A button sends or copies only its visible label, so model text cannot hide a different payload.
// A button that the source never closed may hold half its label, also after the reply stops.
function UiButton({ node }: { node: UiElement }) {
  const actions = React.useContext(UiActionsContext);
  const open = React.useContext(OpenContext) || !node.closed;
  const { copied, copy } = useCopyToClipboard();
  const label = uiText(node);
  if (node.attrs.copy !== undefined) {
    return (
      <Button
        type="button"
        variant="outline"
        size="sm"
        dir="auto"
        className={BUTTON_CLASS}
        disabled={open || !label}
        onClick={() => void copy(label)}
      >
        {copied ? msg("shared.agent.copied") : label}
      </Button>
    );
  }
  return (
    <Button
      type="button"
      variant="outline"
      size="sm"
      dir="auto"
      className={BUTTON_CLASS}
      disabled={open || !actions || actions.busy || !label}
      onClick={() => actions?.send(label)}
    >
      {label}
    </Button>
  );
}

/** Draw one node. A row, cell or item outside its table or list draws only its content. */
function UiNodeView({ node, inPlace = false }: { node: UiNode; inPlace?: boolean }) {
  if (node.kind === "text") return <span className="whitespace-pre-wrap">{node.text}</span>;
  const { attrs, children } = node;
  // Outside their parent these tags would make invalid DOM.
  if (!inPlace && ["tr", "th", "td", "item"].includes(node.tag)) return <Nodes nodes={children} />;
  switch (node.tag) {
    case "stack":
      return (
        <div className="flex min-w-0 flex-col gap-2">
          <Nodes nodes={children} />
        </div>
      );
    case "row":
      return (
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <Nodes nodes={children} />
        </div>
      );
    case "text":
      // A div, not a p: a text may hold rows, tables and lists.
      return (
        <div dir="auto" className={cn("whitespace-pre-wrap", TONE_CLASS[attrs.tone ?? ""])}>
          <Nodes nodes={children} />
        </div>
      );
    case "stat":
      return (
        <div className="min-w-28 flex-1 rounded-lg border border-border px-3 py-2">
          {attrs.label && (
            <div dir="auto" className="text-xs text-muted-foreground">
              {attrs.label}
            </div>
          )}
          <div dir="auto" className="text-lg font-semibold tabular-nums">
            {attrs.value ?? <Nodes nodes={children} />}
          </div>
          {attrs.delta && (
            <div dir="auto" className="text-xs text-muted-foreground tabular-nums">
              {attrs.delta}
            </div>
          )}
        </div>
      );
    case "table":
      return (
        <div className="max-w-full overflow-x-auto">
          <table className="text-sm">
            <tbody>
              <Nodes nodes={children} only={["tr"]} />
            </tbody>
          </table>
        </div>
      );
    case "tr":
      return (
        <tr>
          <Nodes nodes={children} only={["th", "td"]} />
        </tr>
      );
    case "th":
      return (
        <th dir="auto">
          <Nodes nodes={children} />
        </th>
      );
    case "td":
      return (
        <td dir="auto">
          <Nodes nodes={children} />
        </td>
      );
    case "list": {
      const List = attrs.ordered ? "ol" : "ul";
      return (
        <List dir="auto" className="my-0">
          <Nodes nodes={children} only={["item"]} />
        </List>
      );
    }
    case "item":
      return (
        <li>
          <Nodes nodes={children} />
        </li>
      );
    case "progress":
      return <UiProgress label={attrs.label} value={attrs.value} max={attrs.max} />;
    case "badge":
      return (
        // A badge is inline, so it shows only its text.
        <Badge
          variant="outline"
          dir="auto"
          className={cn("max-w-full whitespace-normal break-words", TONE_CLASS[attrs.tone ?? ""])}
        >
          {uiText(node)}
        </Badge>
      );
    case "button":
      return <UiButton node={node} />;
  }
}

/**
 * Draw one ```ui block of a chat answer.
 *
 * Args:
 *   source: The block's markup, complete or still streaming.
 *   open: The block's fence is not closed yet, so more text may come.
 */
export function UiBlock({ source, open }: { source: string; open: boolean }) {
  const nodes = React.useMemo(() => parseUiBlock(source, open), [source, open]);
  return (
    <OpenContext.Provider value={open}>
      <div
        dir="auto"
        className="my-3 flex min-w-0 flex-col gap-2 rounded-xl border border-border p-3"
      >
        <Nodes nodes={nodes} />
      </div>
    </OpenContext.Provider>
  );
}
