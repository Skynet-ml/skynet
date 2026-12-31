"use client";

import { msg } from "@/shared/lib/messages";
import { useId, useState } from "react";

import { cn } from "@/shared/lib/utils";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { ChatText, Desktop, GitBranch, PencilSimple } from "@/shared/ui/icons";
import { InfoRows } from "@/shared/ui/info-rows";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Bone, TextBone } from "@/shared/ui/skeleton";
import { blockText, counted } from "../text";
import type { HandoffContents, Machine } from "../types";

interface MoveChatDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  load: "loading" | "failed" | "ready";
  machines: Machine[];
  contents: HandoffContents | null;
  /** The agent works now, so the move waits for the end of its answer. */
  working: boolean;
  onMove: (machine: Machine) => void;
  onRetry: () => void;
  onLinkComputer: () => void;
}

/** Choose the computer for a chat, and see what goes with it. The move itself shows in the chat. */
export function MoveChatDialog({
  open,
  onOpenChange,
  load,
  machines,
  contents,
  working,
  onMove,
  onRetry,
  onLinkComputer,
}: MoveChatDialogProps) {
  const [picked, setPicked] = useState<string | null>(null);
  const free = machines.filter((machine) => machine.block === null);
  // One free computer needs no choice.
  const chosen =
    free.find((machine) => machine.id === picked) ?? (free.length === 1 ? free[0] : null);
  const none = load === "ready" && machines.length === 0;
  const close = (next: boolean) => {
    if (!next) setPicked(null);
    onOpenChange(next);
  };
  return (
    <ConfirmDialog
      open={open}
      onOpenChange={close}
      title={msg(none ? "machine_handoff.none_title" : "machine_handoff.title")}
      description={msg(none ? "machine_handoff.none_linked" : "machine_handoff.description")}
      cancelLabel={msg("machine_handoff.cancel")}
      confirmLabel={
        none ? msg("machine_handoff.link") : chosen ? msg("machine_handoff.move_to", { name: chosen.name }) : msg("machine_handoff.move")
      }
      confirmDisabled={!none && !chosen}
      onConfirm={() => {
        if (none) onLinkComputer();
        else if (chosen) onMove(chosen);
        close(false);
      }}
    >
      {load === "loading" && <Loading />}
      {load === "failed" && (
        <InlineErrorRow
          title={msg("machine_handoff.list_failed")}
          message={msg("machine_handoff.list_failed_hint")}
          action={
            <Button variant="ghost" size="xs" onClick={onRetry}>
              {msg("machine_handoff.retry")}
            </Button>
          }
        />
      )}
      {load === "ready" && !none && (
        <div className="flex min-w-0 flex-col gap-4">
          <Machines machines={machines} chosen={chosen?.id ?? null} onChoose={setPicked} />
          {contents && <Contents contents={contents} needsRepository={chosen?.needsRepository} />}
          {working && <p className="text-xs text-muted-foreground">{msg("machine_handoff.waits")}</p>}
        </div>
      )}
    </ConfirmDialog>
  );
}

export function Machines({
  machines,
  chosen,
  onChoose,
}: {
  machines: Machine[];
  chosen: string | null;
  onChoose: (id: string) => void;
}) {
  const group = useId();
  return (
    <fieldset className="flex max-h-56 min-w-0 flex-col gap-2 overflow-y-auto">
      <legend className="sr-only">{msg("machine_handoff.computers")}</legend>
      {machines.map(({ id, name, block }) => (
        <label
          key={id}
          className={cn(
            "flex min-h-11 items-center gap-3 border border-border/60 px-3 py-2 transition-colors",
            "has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-inset has-[:focus-visible]:ring-ring",
            block ? "cursor-not-allowed" : "cursor-pointer hover:bg-accent/40",
            chosen === id && "border-primary-fill bg-accent/55",
          )}
        >
          <input
            type="radio"
            name={group}
            value={id}
            checked={chosen === id}
            disabled={block !== null}
            onChange={() => onChoose(id)}
            className="size-4 shrink-0 accent-[var(--primary)]"
          />
          <Desktop className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
          <span className="flex min-w-0 flex-1 flex-col items-start">
            <span
              dir="auto"
              title={name}
              className={cn(
                "max-w-full truncate text-sm font-medium",
                block && "text-muted-foreground",
              )}
            >
              {name}
            </span>
            {block && (
              <span className="text-xs text-muted-foreground">{blockText(block)}</span>
            )}
          </span>
        </label>
      ))}
    </fieldset>
  );
}

function Contents({
  contents: { messages, code },
  needsRepository = false,
}: {
  contents: HandoffContents;
  needsRepository?: boolean;
}) {
  const changes = code
    ? [
        code.filesNotCommitted > 0 && counted("files", code.filesNotCommitted),
        !!code.commitsNotPushed && counted("commits", code.commitsNotPushed),
      ].filter((line) => line !== false)
    : [];
  return (
    <div className="flex flex-col gap-2">
      <p className="text-sm font-medium">{msg("machine_handoff.goes")}</p>
      <InfoRows
        className="text-sm"
        rows={[
          { icon: ChatText, label: msg("machine_handoff.chat"), value: counted("messages", messages) },
          ...(code
            ? [
                ...(code.branch === null
                  ? []
                  : [{ icon: GitBranch, label: msg("machine_handoff.branch"), value: code.branch, dir: "ltr" as const }]),
                // With no count of the commits, "all pushed" could be false.
                ...(changes.length === 0 && code.commitsNotPushed === null
                  ? []
                  : [
                      {
                        icon: PencilSimple,
                        label: msg("machine_handoff.changes"),
                        value: changes.length
                          ? changes.map((line) => (
                              <span key={line} className="block">
                                {line}
                              </span>
                            ))
                          : msg("machine_handoff.no_changes"),
                      },
                    ]),
              ]
            : []),
        ]}
      />
      {needsRepository && (
        <p className="text-xs text-muted-foreground">{msg("machine_handoff.brings_repository")}</p>
      )}
      <p className="text-xs text-pretty text-muted-foreground">
        {msg(code ? "machine_handoff.stays" : "machine_handoff.stays_no_code")}
      </p>
    </div>
  );
}

function Loading() {
  return (
    <div role="status" aria-label={msg("machine_handoff.loading")} className="flex flex-col gap-2">
      {[0, 1].map((row) => (
        <div
          key={row}
          className="flex min-h-11 items-center gap-3 border border-border/60 px-3 py-2"
        >
          <Bone className="size-4 rounded-full" />
          <Bone className="size-4" />
          <span className="text-sm">
            <TextBone>{msg("machine_handoff.computers")}</TextBone>
          </span>
        </div>
      ))}
    </div>
  );
}
