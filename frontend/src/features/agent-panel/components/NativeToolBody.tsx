"use client";

import * as React from "react";
import { AgentRobot, Check, FileCode, Globe, MagnifyingGlass, Plug } from "@/shared/ui/icons";
import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";

import type { NativeToolView, TodoItem, WebHit } from "../lib/native-tool-view";
import { FileChangesList } from "./CliTurnParts";

// Long text shows its first lines and long lists their first items until the
// reader asks for more, as Claude Code folds a tool's output.
const TEXT_LINES = 12;
const LIST_ITEMS = 8;

const SUBAGENT_STATUS = {
  running: "agent.subagents.status.running",
  done: "agent.subagents.status.done",
  error: "agent.subagents.status.failed",
  stopped: "agent.subagents.status.stopped",
} as const;

/**
 * The card a local CLI's own tool call opens to: a file read, an edit, a
 * search, a web lookup, a to-do list or a subagent, each drawn from its
 * parsed arguments and result.
 */
export function NativeToolBody({
  view,
  status,
}: {
  view: Exclude<NativeToolView, { type: "mcp" }>;
  status: "running" | "done" | "error" | "stopped";
}) {
  // A failed call's result is its error, which the row shows on its own.
  const failed = status === "error";
  switch (view.type) {
    case "read":
      return (
        <div className="flex min-w-0 flex-col gap-1.5" data-testid="tool-native-read">
          <PathChip path={view.path} />
          {!failed && view.excerpt.trim() && <FoldedText text={view.excerpt} />}
        </div>
      );
    case "edit":
      return <FileChangesList changes={[{ path: view.path, change: "modify", diff: view.diff }]} />;
    case "write":
      return (
        <div className="flex min-w-0 flex-col gap-1.5" data-testid="tool-native-write">
          <PathChip path={view.path} />
          {view.content.trim() && <FoldedText text={view.content} />}
        </div>
      );
    case "search":
      return (
        <div className="flex min-w-0 flex-col gap-1.5" data-testid="tool-native-search">
          <QueryLine icon={MagnifyingGlass} query={view.query} scope={view.scope} />
          {!failed && status === "done" && (
            <FoldedList
              items={view.results}
              render={(line) => (
                <bdi dir="ltr" className="block truncate font-mono" title={line}>
                  {line}
                </bdi>
              )}
            />
          )}
        </div>
      );
    case "web":
      return (
        <div className="flex min-w-0 flex-col gap-1.5" data-testid="tool-native-web">
          <QueryLine icon={Globe} query={view.target} />
          {!failed && view.hits.length > 0 && <FoldedList items={view.hits} render={(hit) => <WebHitRow hit={hit} />} />}
          {!failed && view.text && <FoldedText text={view.text} prose />}
        </div>
      );
    case "todo":
      return <Checklist items={view.items} />;
    case "subagent":
      return (
        <div
          className="flex min-w-0 flex-col gap-1.5 rounded-lg border border-border/50 px-2.5 py-2"
          data-testid="tool-native-subagent"
        >
          <div className="flex min-w-0 items-center gap-2 text-[0.75rem]">
            <AgentRobot className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
            <span dir="auto" className="min-w-0 flex-1 truncate font-medium text-foreground/90">
              {view.description || view.agentType}
            </span>
            {view.agentType && view.description && (
              <span dir="ltr" className="shrink-0 rounded bg-muted/60 px-1.5 font-mono text-[0.6875rem] text-muted-foreground">
                {view.agentType}
              </span>
            )}
            <span
              className={cn(
                "shrink-0 text-[0.6875rem]",
                status === "error"
                  ? "text-[var(--status-failed)]"
                  : status === "stopped"
                    ? "text-[var(--status-cancelled)]"
                    : status === "running"
                    ? "text-[var(--status-running)]"
                      : "text-[var(--status-success)]",
              )}
            >
              {msg(SUBAGENT_STATUS[status])}
            </span>
          </div>
          {view.prompt && <FoldedText text={view.prompt} prose />}
        </div>
      );
  }
}

/** An MCP call's header: its server and tool, above its arguments. */
export function McpHeader({ server, tool }: { server: string; tool: string }) {
  return (
    <div className="flex min-w-0 items-center gap-1.5 text-[0.75rem]" data-testid="tool-native-mcp">
      <Plug className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
      <bdi dir="ltr" className="min-w-0 truncate font-mono">
        {server && <span className="text-muted-foreground">{server} · </span>}
        <span className="text-foreground/90">{tool}</span>
      </bdi>
    </div>
  );
}

function PathChip({ path }: { path: string }) {
  return (
    <span className="inline-flex min-w-0 max-w-full items-center gap-1.5 self-start rounded-md border border-border/50 bg-muted/30 px-1.5 py-0.5 text-[0.6875rem]">
      <FileCode className="size-3 shrink-0 text-muted-foreground" aria-hidden="true" />
      <bdi dir="ltr" className="min-w-0 truncate font-mono text-foreground/90" title={path}>
        {path}
      </bdi>
    </span>
  );
}

function QueryLine({ icon: Icon, query, scope }: { icon: typeof Globe; query: string; scope?: string }) {
  return (
    <div className="flex min-w-0 items-baseline gap-1.5 text-[0.75rem]">
      <Icon className="size-3.5 shrink-0 self-center text-muted-foreground" aria-hidden="true" />
      <bdi dir="ltr" className="min-w-0 truncate font-mono text-foreground/90" title={query}>
        {query}
      </bdi>
      {scope && (
        <bdi dir="ltr" className="min-w-0 shrink truncate font-mono text-[0.6875rem] text-muted-foreground" title={scope}>
          {scope}
        </bdi>
      )}
    </div>
  );
}

function WebHitRow({ hit }: { hit: WebHit }) {
  const host = hit.url ? hostOf(hit.url) : "";
  return (
    <span className="flex min-w-0 items-baseline gap-2">
      {hit.url && /^https?:\/\//.test(hit.url) ? (
        <a
          href={hit.url}
          target="_blank"
          rel="noopener noreferrer"
          dir="auto"
          className="min-w-0 truncate text-foreground/90 underline-offset-2 hover:underline"
        >
          {hit.title}
        </a>
      ) : (
        <span dir="auto" className="min-w-0 truncate text-foreground/90">
          {hit.title}
        </span>
      )}
      {host && host !== hit.title && (
        <bdi dir="ltr" className="shrink-0 font-mono text-[0.625rem] text-muted-foreground">
          {host}
        </bdi>
      )}
    </span>
  );
}

function hostOf(url: string): string {
  try {
    return new URL(url).hostname;
  } catch {
    return "";
  }
}

function Checklist({ items }: { items: readonly TodoItem[] }) {
  return (
    <ol className="flex min-w-0 flex-col gap-0.5 text-[0.75rem]" aria-label={msg("agent.cli.todos")}>
      {items.map((item, i) => (
        <li key={i} className="flex min-w-0 items-start gap-2" data-status={item.status}>
          <span
            aria-hidden="true"
            className={cn(
              "flex h-4 shrink-0 items-center",
              item.status === "completed"
                ? "text-[var(--status-success)]"
                : item.status === "in_progress"
                  ? "text-[var(--status-running)]"
                  : "text-muted-foreground/40",
            )}
          >
            {item.status === "completed" ? (
              <Check className="size-3.5" />
            ) : (
              <span className="flex size-3.5 items-center justify-center rounded-full border-[1.5px] border-current">
                {item.status === "in_progress" && <span className="size-1.5 rounded-full bg-current" />}
              </span>
            )}
          </span>
          <span
            dir="auto"
            className={cn(
              "min-w-0 flex-1",
              item.status === "completed" ? "text-muted-foreground line-through" : "text-foreground/90",
            )}
          >
            {item.text}
          </span>
          <span className="sr-only">{msg(`agent.cli.todo_status.${item.status}`)}</span>
        </li>
      ))}
    </ol>
  );
}

export function ShowMoreButton({ expanded, label, onClick }: { expanded: boolean; label: string; onClick: () => void }) {
  return (
    <button
      type="button"
      aria-expanded={expanded}
      onClick={onClick}
      className="cursor-pointer self-start text-[0.6875rem] text-muted-foreground underline-offset-2 hover:text-foreground hover:underline"
    >
      {expanded ? msg("shared.agent.show_less") : label}
    </button>
  );
}

/** Text that shows its first lines, with a control for the rest. */
function FoldedText({ text, prose = false }: { text: string; prose?: boolean }) {
  const [expanded, setExpanded] = React.useState(false);
  const all = text.replace(/\n+$/, "").split("\n");
  const hidden = all.length - TEXT_LINES;
  const shown = expanded || hidden <= 0 ? all : all.slice(0, TEXT_LINES);
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <pre
        dir={prose ? "auto" : "ltr"}
        className={cn(
          "max-h-96 overflow-auto rounded-md border border-border/40 bg-background/70 px-2.5 py-1.5 text-[0.6875rem]/[1.55] text-foreground/85",
          prose ? "whitespace-pre-wrap font-sans" : "whitespace-pre font-mono",
        )}
      >
        {shown.join("\n")}
      </pre>
      {hidden > 0 && (
        <ShowMoreButton
          expanded={expanded}
          label={formatMsg("agent_run.transcript.show_more", { n: hidden })}
          onClick={() => setExpanded((v) => !v)}
        />
      )}
    </div>
  );
}

/** A result list that shows its first items, with a control for the rest; "No results" when empty. */
function FoldedList<T>({ items, render }: { items: readonly T[]; render: (item: T) => React.ReactNode }) {
  const [expanded, setExpanded] = React.useState(false);
  if (items.length === 0) {
    return <div className="text-[0.6875rem] text-muted-foreground/70">{msg("agent.tool.results.none")}</div>;
  }
  const shown = expanded ? items : items.slice(0, LIST_ITEMS);
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <ul className="flex min-w-0 flex-col gap-0.5 text-[0.6875rem]/[1.55]">
        {shown.map((item, i) => (
          <li key={i} className="min-w-0">
            {render(item)}
          </li>
        ))}
      </ul>
      {items.length > LIST_ITEMS && (
        <ShowMoreButton
          expanded={expanded}
          label={msg("shared.agent.show_more")}
          onClick={() => setExpanded((v) => !v)}
        />
      )}
    </div>
  );
}
