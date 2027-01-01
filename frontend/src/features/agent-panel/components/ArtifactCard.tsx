"use client";

import * as React from "react";

import {
  ArtifactDialog,
  cardKey,
  endArtifactDraft,
  isArtifactKind,
  openArtifact,
  publishArtifactDraft,
  titleDir,
  type ArtifactKind,
} from "@/features/artifacts";
import { msg } from "@/shared/lib/messages";
import { ArrowUpRight, FileText, Warning } from "@/shared/ui/icons";
import { Spinner } from "@/shared/ui/spinner";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/shared/ui/primitives/tooltip";
import type { AgentMessage, AgentToolCall } from "@/shared/ui/agent/types";

import { isPendingToolCall } from "../lib/pending-tool-calls";
import { queueAgentPrompt } from "../lib/prompt-queue";

// A call that ended this long ago is from a saved chat: its card does not open the pane.
const FRESH_MS = 15_000;
const stale = (endedAt: number | null) => Date.now() - (endedAt ?? 0) > FRESH_MS;
// Each call opens its artifact once, even when its card mounts again.
const autoOpened = new Set<string>();
// Rows that went while running. A started call of the same tool takes a
// placeholder's entry (tool set) in the same effects pass; the rest end their
// draft after it.
const handoffs: Array<{ callId: string; tool: string | null }> = [];

interface ArtifactCallInfo {
  id: string | null;
  title: string;
  kind: ArtifactKind | null;
  version: number | null;
  /** The full text the call writes; null for an edit by replacement. */
  content: string | null;
}

function record(value: unknown): Record<string, unknown> {
  if (typeof value === "string") {
    try {
      return record(JSON.parse(value));
    } catch {
      return {};
    }
  }
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

const str = (v: unknown) => (typeof v === "string" && v ? v : null);

/**
 * Read an artifact tool call's artifact from its arguments and result.
 *
 * Args:
 *   call: A create, rewrite or update artifact call.
 *
 * Returns:
 *   The artifact's id, title, kind and version, each null until known.
 */
export function artifactCallInfo(call: AgentToolCall): ArtifactCallInfo {
  const payload = record(call.payload);
  const args = record(payload.arguments);
  const outer = record(payload.result);
  const result = Object.keys(record(outer.artifact)).length ? record(outer.artifact) : outer;
  const kind = result.kind ?? args.kind;
  const version = result.latest_version ?? result.number ?? result.version;
  return {
    id: str(result.id) ?? str(result.artifact_id) ?? str(args.artifact_id) ?? str(args.id),
    title: str(result.title) ?? str(args.title) ?? "",
    kind: isArtifactKind(kind) ? kind : null,
    version: typeof version === "number" ? version : null,
    content: typeof args.content === "string" ? args.content : null,
  };
}

/**
 * Find the artifact calls whose card a later call of the same turn replaces.
 *
 * One turn makes one version of an artifact, so the chat shows one card for
 * it: the turn's last write. A later write that failed replaces nothing.
 * An edit whose arguments have not arrived yet has no artifact id: it counts
 * as a write of the turn's last known artifact, or of the next one when none
 * came before, so a run of edits shows one loading card, not one per edit.
 *
 * Args:
 *   messages: The chat's messages; a user message starts a new turn.
 *   isArtifact: Whether a tool name is an artifact tool.
 *
 * Returns:
 *   The ids of the calls whose card the chat leaves out.
 */
export function replacedArtifactCalls(
  messages: AgentMessage[],
  isArtifact: (tool: string) => boolean,
): Set<string> {
  const replaced = new Set<string>();
  const turns: AgentToolCall[][] = [[]];
  for (const message of messages) {
    if (message.role === "user") turns.push([]);
    else
      turns[turns.length - 1]?.push(...(message.toolCalls ?? []).filter((c) => isArtifact(c.tool)));
  }
  for (const calls of turns) {
    const keys: Array<string | null> = calls.map((call) => {
      const id = artifactCallInfo(call).id;
      // A create with no id yet makes a new artifact, so it keeps its own card.
      return id ?? (call.tool.startsWith("create") ? `new:${call.id}` : null);
    });
    let known: string | null = null;
    for (let i = 0; i < keys.length; i++) {
      const key = keys[i];
      if (key && !key.startsWith("new:")) known = key;
      else if (!key) keys[i] = known;
    }
    known = null;
    for (let i = keys.length - 1; i >= 0; i--) {
      const key = keys[i];
      if (key && !key.startsWith("new:")) known = key;
      else if (!key) keys[i] = known ?? "edit";
    }
    const later = new Set<string>();
    for (let i = calls.length - 1; i >= 0; i--) {
      const call = calls[i];
      const key = keys[i];
      if (!call || !key) continue;
      if (later.has(key)) replaced.add(call.id);
      else if (call.status !== "error") later.add(key);
    }
  }
  return replaced;
}

/**
 * The chat's card for an artifact call: its title, kind and version, as a
 * button that opens the artifact's tab. While the call runs, it streams
 * the call's text into the pane; a `tool_pending` row opens the draft tab
 * before its arguments arrive. A new result opens the pane once. With no
 * pane on screen, the card opens the artifact full screen.
 */
export function ArtifactCard({ call }: { call: AgentToolCall }) {
  const info = artifactCallInfo(call);
  const { id, title, kind, version, content } = info;
  const running = call.status === "running";
  // A saved chat stores a write it never finished as "done" with no end time.
  const unfinished = call.status === "done" && call.endedAt === null;
  // The version the card shows full screen, when no pane is on screen to take it.
  const [alone, setAlone] = React.useState<{ version: number | null } | null>(null);

  // The placeholder this call took over, so its draft keeps the placeholder's tab.
  const takeover = React.useRef<{ callId: string; replaces?: string } | null>(null);
  const placeholder = isPendingToolCall(call);
  React.useEffect(() => {
    // StrictMode runs the cleanup below and then this effect again: the row takes its own entry back.
    const own = handoffs.findIndex((h) => h.callId === call.id);
    if (own >= 0) handoffs.splice(own, 1);
    if (takeover.current?.callId !== call.id) {
      // One network chunk can carry `tool_start` and `tool_end`, so a started call can mount already ended.
      // A call that ended long ago is from a saved chat, so it takes no running placeholder's tab.
      const old = !running && stale(call.endedAt);
      const at = placeholder || old ? -1 : handoffs.findIndex((h) => h.tool === call.tool);
      takeover.current = {
        callId: call.id,
        replaces: at < 0 ? undefined : handoffs.splice(at, 1)[0]?.callId,
      };
      const { replaces } = takeover.current;
      // An ended call renames the placeholder's tab first, so its end or save acts on that tab.
      if (!running && replaces)
        publishArtifactDraft({ callId: call.id, artifactId: id, title, kind, content, replaces });
    }
    if (!running) return;
    const { replaces } = takeover.current;
    publishArtifactDraft({ callId: call.id, artifactId: id, title, kind, content, replaces });
  }, [running, call.id, call.tool, call.endedAt, placeholder, id, title, kind, content]);

  // The id of a finished, saved artifact; null while the call runs or when it saved nothing.
  const saved = !running && call.status !== "error" && !unfinished ? id : null;
  // A call that fails, is stopped or saves nothing ends its draft, so no tab stays "Writing…".
  const ended = !running && !saved;
  React.useEffect(() => {
    if (ended) endArtifactDraft({ callId: call.id, artifactId: id, failed: true });
  }, [ended, call.id, id]);

  // A row that goes while it runs (its call started under a new id, or the
  // turn cleared its placeholder) takes its draft away.
  const live = React.useRef({ running, id });
  React.useEffect(() => {
    live.current = { running, id };
  });
  React.useEffect(() => {
    const callId = call.id;
    const row = live;
    return () => {
      if (!row.current.running) return;
      const end = { callId, artifactId: row.current.id, failed: false };
      // At `tool_start` the started call's card mounts after this cleanup runs and
      // takes a placeholder's entry. Only a placeholder's entry has a tool to match.
      const handoff = { callId, tool: placeholder ? call.tool : null };
      handoffs.push(handoff);
      queueMicrotask(() => {
        const at = handoffs.indexOf(handoff);
        if (at < 0) return;
        handoffs.splice(at, 1);
        endArtifactDraft(end);
      });
    };
  }, [call.id, call.tool, placeholder]);

  React.useEffect(() => {
    if (running || ended || !id || autoOpened.has(call.id)) return;
    autoOpened.add(call.id);
    // Here the call is "done" and not unfinished, so it has an end time.
    if (stale(call.endedAt)) return;
    // The pane can mount in the same commit after this card, so the open waits for its listeners.
    queueMicrotask(() => openArtifact({ id, callId: call.id, title, kind }));
  }, [running, ended, id, call.id, call.endedAt, title, kind]);

  const name = title || msg("artifacts.untitled");
  // One quiet row with a hairline border, as the Claude app's turn card shows an artifact.
  const box =
    "flex min-h-9 w-full items-center gap-2 rounded-lg border border-border px-3 py-1.5 text-start";

  if (!saved) {
    const failed = !running;
    return (
      <div className={box} role={running ? "status" : undefined}>
        {running ? (
          <Spinner now className="size-4 shrink-0 text-muted-foreground" />
        ) : (
          <Warning className="size-4 shrink-0 text-destructive" aria-hidden />
        )}
        <span dir={titleDir(name)} className="min-w-0 flex-1 truncate text-sm text-foreground">
          {name}
        </span>
        <span className="shrink-0 text-xs text-muted-foreground">
          {failed ? msg("artifacts.card_failed") : msg("artifacts.writing")}
        </span>
      </div>
    );
  }

  return (
    <>
      <button
        type="button"
        data-artifact-card={version !== null ? cardKey(saved, version) : undefined}
        className={`${box} cursor-pointer transition-colors hover:bg-accent focus-visible:outline-2 focus-visible:outline-ring`}
        onClick={() => {
          if (!openArtifact({ id: saved, version, title, kind })) setAlone({ version });
        }}
      >
        <FileText className="size-4 shrink-0 text-muted-foreground" aria-hidden />
        <span dir={titleDir(name)} className="min-w-0 flex-1 truncate text-sm text-foreground">
          {name}
        </span>
        <TooltipProvider>
          <Tooltip>
            <TooltipTrigger asChild>
              <span data-open-icon className="shrink-0 rounded-md p-1 text-muted-foreground">
                <ArrowUpRight className="size-3.5" aria-hidden />
              </span>
            </TooltipTrigger>
            <TooltipContent side="top">{msg("artifacts.kit.open_row")}</TooltipContent>
          </Tooltip>
        </TooltipProvider>
      </button>
      {alone && (
        <ArtifactDialog
          tab={{
            key: saved,
            slot: saved,
            id: saved,
            title,
            kind,
            version: alone.version,
            writing: false,
            callId: null,
            draft: null,
            failed: false,
            reload: 0,
            saved: 0,
          }}
          onClose={() => setAlone(null)}
          onVersion={(v) => setAlone({ version: v })}
          onSendError={queueAgentPrompt}
        />
      )}
    </>
  );
}
