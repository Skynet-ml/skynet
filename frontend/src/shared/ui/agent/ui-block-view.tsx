"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { useCopyToClipboard } from "@/shared/ui/copy-button";
import { Badge } from "@/shared/ui/primitives/badge";
import { Button } from "@/shared/ui/primitives/button";
import { ProgressBar } from "@/shared/ui/progress-bar";

import { parseUiBlock, uiText, type UiElement, type UiNode } from "./ui-block";

/** What a ui block's button may do: send a chat message. Without it, send buttons are off. */
export interface UiActions {
  send?: (text: string) => void;
}

export const UiActionsContext = React.createContext<UiActions>({});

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

/** Draw `nodes`; each key is its index, so a node keeps its state while later ones stream in. */
function Nodes({ nodes, only }: { nodes: readonly UiNode[]; only?: readonly string[] }) {
  return nodes.map((node, i) =>
    only && (node.kind === "text" || !only.includes(node.tag)) ? null : (
      <UiNodeView key={i} node={node} />
    ),
  );
}

function UiButton({ node }: { node: UiElement }) {
  const { send } = React.useContext(UiActionsContext);
  const open = React.useContext(OpenContext);
  const { copied, copy } = useCopyToClipboard();
  const label = uiText(node);
  const copyText = node.attrs.copy;
  if (copyText !== undefined) {
    const text = copyText === "true" ? label : copyText;
    return (
      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={open}
        onClick={() => void copy(text)}
      >
        {copied ? msg("shared.agent.copied") : label || msg("shared.agent.copy")}
      </Button>
    );
  }
  const message = node.attrs.send && node.attrs.send !== "true" ? node.attrs.send : label;
  return (
    <Button
      type="button"
      variant="outline"
      size="sm"
      disabled={open || !send || !message}
      title={send ? undefined : msg("shared.agent.ui_send_off")}
      onClick={() => send?.(message)}
    >
      {label || message}
    </Button>
  );
}

function UiNodeView({ node }: { node: UiNode }) {
  if (node.kind === "text") return <span className="whitespace-pre-wrap">{node.text}</span>;
  const { attrs, children } = node;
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
      return (
        <p className={cn("m-0 whitespace-pre-wrap", TONE_CLASS[attrs.tone ?? ""])}>
          <Nodes nodes={children} />
        </p>
      );
    case "stat":
      return (
        <div className="min-w-28 flex-1 rounded-lg border border-border px-3 py-2">
          {attrs.label && <div className="text-xs text-muted-foreground">{attrs.label}</div>}
          <div className="text-lg font-semibold tabular-nums">
            {attrs.value ?? <Nodes nodes={children} />}
          </div>
          {attrs.delta && (
            <div className="text-xs text-muted-foreground tabular-nums">{attrs.delta}</div>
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
        <th>
          <Nodes nodes={children} />
        </th>
      );
    case "td":
      return (
        <td>
          <Nodes nodes={children} />
        </td>
      );
    case "list": {
      const List = attrs.ordered ? "ol" : "ul";
      return (
        <List className="my-0">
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
    case "progress": {
      const max = num(attrs.max, 100);
      const value = num(attrs.value, 0);
      return (
        <div className="flex min-w-40 flex-1 flex-col gap-1">
          <div className="flex justify-between gap-2 text-xs text-muted-foreground">
            <span>{attrs.label}</span>
            <span className="tabular-nums">{attrs.value}</span>
          </div>
          <ProgressBar value={value} max={max} aria-label={attrs.label} />
        </div>
      );
    }
    case "badge":
      return (
        <Badge variant="outline" className={TONE_CLASS[attrs.tone ?? ""]}>
          <Nodes nodes={children} />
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
