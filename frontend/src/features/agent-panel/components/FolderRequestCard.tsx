"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { useOwnFolderPicker } from "@/features/computer-links/wsl-folders";
import { useEngineOn } from "@/features/devices";
import { useCanPickFolder } from "@/shared/hooks/use-can-pick-folder";
import { useLiveAnswer } from "@/shared/hooks/use-live-answer";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { StepRow } from "@/shared/ui/agent/activity-steps";
import type { AgentToolCall } from "@/shared/ui/agent/types";
import { Folder, FolderOpen, type Icon } from "@/shared/ui/icons";
import { BusyLabel } from "@/shared/ui/spinner";
import { Button } from "@/shared/ui/primitives/button";

import { exactText, visibleText } from "../lib/exact-value";
import type { PendingApprovalPayload } from "../lib/types";

/** The chat panel binds the picked folder to the chat and sends the follow-up message. */
export const FOLDER_PICKED_EVENT = "agent:folder-picked";

/** The frame both folder cards share, as Codex's permission prompt: the ask, the reason, the path, the answers. */
function FolderCardFrame({
  icon: Glyph,
  title,
  reason,
  children,
  actions,
  className,
}: {
  icon: Icon;
  title: string;
  reason: string;
  children?: React.ReactNode;
  actions: React.ReactNode;
  className?: string;
}) {
  return (
    <div className={cn("rounded-md border border-border/50 bg-white dark:bg-card overflow-hidden", className)}>
      <div className="flex items-start gap-2.5 px-4 py-2.5">
        <span className="inline-flex size-7 shrink-0 items-center justify-center bg-foreground/10 text-foreground/70">
          <Glyph className="size-3.5" aria-hidden="true" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="text-[0.875rem] font-semibold leading-tight text-foreground">{title}</div>
          {reason && (
            <p dir="auto" className="mt-1 text-[0.75rem] leading-snug text-muted-foreground">
              {reason}
            </p>
          )}
          {children}
        </div>
      </div>
      <div className="flex items-center gap-2 px-4 py-2.5 border-t border-border/40 *:flex-1">{actions}</div>
    </div>
  );
}

/**
 * The agent's ask for a folder whose path it does not know (request_folder).
 * The button opens the folder picker. The pick goes to the chat panel,
 * which binds it, so the next turn runs commands there. After the pick the
 * card folds into one quiet row.
 */
export function FolderRequestCard({ call }: { call: AgentToolCall }) {
  const [picked, setPicked] = React.useState<string | null>(null);
  const engineOn = useEngineOn();
  const pickOwnFolder = useOwnFolderPicker();
  const ask = useLiveAnswer();
  const canPick = useCanPickFolder();
  const args = (call.payload?.arguments ?? {}) as Record<string, unknown>;
  const reason = typeof args.reason === "string" ? args.reason.trim() : "";

  const pick = async () => {
    try {
      const path = engineOn
        ? await pickOwnFolder("agent.workspace.linux_new_chat")
        : await ask(async () => (await window.skynetDesktop?.pickFolder?.()) ?? null);
      if (!path) return;
      setPicked(path);
      window.dispatchEvent(new CustomEvent(FOLDER_PICKED_EVENT, { detail: { path } }));
    } catch {
      toast.error(msg("submit.v2.repo.folder.pick_failed"));
    }
  };

  if (picked) {
    return (
      <StepRow
        icon={FolderOpen}
        label={msg("agent.folder_request.chosen")}
        detail={
          <span dir="ltr" className="font-mono" title={picked}>
            {picked}
          </span>
        }
        status="done"
      />
    );
  }
  if (call.status !== "done" || !canPick) {
    return (
      <StepRow
        icon={Folder}
        label={msg("agent.folder_request.title")}
        detail={reason ? <span dir="auto" title={reason}>{reason}</span> : null}
        status={call.status}
      />
    );
  }
  return (
    <FolderCardFrame
      icon={Folder}
      title={msg("agent.folder_request.title")}
      reason={reason}
      actions={
        <Button type="button" size="sm" onClick={() => void pick()}>
          {msg("agent.folder_request.choose")}
        </Button>
      }
    >
      <p className="mt-2 text-[0.6875rem] text-muted-foreground">{msg("agent.folder_request.hint")}</p>
    </FolderCardFrame>
  );
}

/**
 * The approval for the agent's `use_folder` call, or a `set_environment` switch to a folder: the agent named a folder,
 * and the trust mode asks first. Allow once opens that one folder; the next
 * folder asks again, as Codex asks for each path.
 */
export function FolderAccessCard({
  payload,
  onResolve,
  className,
}: {
  payload: PendingApprovalPayload;
  onResolve: (approved: boolean) => void | Promise<void>;
  className?: string;
}) {
  const path = exactText(String(payload.arguments?.path ?? payload.arguments?.target ?? ""));
  const reason = visibleText(String(payload.arguments?.reason ?? "").trim());
  const [busy, setBusy] = React.useState<"allow" | "deny" | null>(null);

  const resolve = async (approved: boolean) => {
    setBusy(approved ? "allow" : "deny");
    try {
      await onResolve(approved);
    } finally {
      setBusy(null);
    }
  };

  return (
    <FolderCardFrame
      icon={FolderOpen}
      title={msg("agent.folder_access.title")}
      reason={reason}
      className={className}
      actions={
        <>
          <Button type="button" size="sm" variant="outline" disabled={busy !== null} onClick={() => void resolve(false)}>
            <BusyLabel busy={busy === "deny"} name="folder-access-deny">
              {msg("agent.folder_access.deny")}
            </BusyLabel>
          </Button>
          <Button type="button" size="sm" disabled={busy !== null} onClick={() => void resolve(true)}>
            <BusyLabel busy={busy === "allow"} name="folder-access-allow">
              {msg("agent.tool.use_folder.confirm")}
            </BusyLabel>
          </Button>
        </>
      }
    >
      <code
        dir="ltr"
        className="mt-2 block w-fit max-w-full whitespace-pre-wrap break-all rounded bg-muted px-1.5 py-0.5 font-mono text-[0.75rem] text-foreground"
      >
        {path}
      </code>
      <p className="mt-2 text-[0.6875rem] text-muted-foreground">{msg("agent.folder_access.hint")}</p>
    </FolderCardFrame>
  );
}
