"use client";

import type * as React from "react";
import { titleDir } from "@/features/artifacts";
import { formatCentsUsd } from "@/features/billing";
import { formatMsg, msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { FileCode, PencilSimple, Plug, TerminalWindow } from "@/shared/ui/icons";

import { ApprovalChoices } from "./ApprovalChoices";
import { ApprovalShell, SEVERITY_STYLES } from "./ApprovalShell";
import { AutoReviewDeniedRow } from "./AutoReviewDeniedRow";
import { FolderAccessCard } from "./FolderRequestCard";
import { SecretRequestCard } from "./SecretRequestCard";
import { useWizardStateOptional, type SetupSummary } from "../hooks/use-wizard-state";
import { getToolMeta } from "../lib/tool-meta";
import type { ApprovalChoice, ApprovalKind, PendingApprovalPayload } from "../lib/types";

interface ApprovalCardProps {
  payload: PendingApprovalPayload;
  onResolve: (approved: boolean, choice?: ApprovalChoice) => void | Promise<void>;
  /** A local CLI's approval gets T3 Code's "Cancel turn" answer with it. */
  onCancel?: () => void | Promise<void>;
  className?: string;
}

/**
 * Approval prompt rendered inline in the chat thread when the agent is
 * about to run a gated MCP tool. Translates the technical tool name and
 * arguments into Hebrew plain-language copy. The header shows the title
 * only and opens the raw arguments (SKY-799).
 */
export function ApprovalCard({ payload, onResolve, onCancel, className }: ApprovalCardProps) {
  if (payload.tool === "request_secret") {
    return <SecretRequestCard payload={payload} onResolve={onResolve} className={className} />;
  }
  // A switch to a folder through set_environment opens a folder of the user's too, so it asks the same way.
  const folderSwitch =
    payload.tool === "set_environment" &&
    String(payload.arguments?.kind ?? "")
      .trim()
      .toLowerCase() === "folder";
  if ((payload.tool === "use_folder" || folderSwitch) && !payload.auto_review?.denied) {
    return <FolderAccessCard payload={payload} onResolve={onResolve} className={className} />;
  }
  if (payload.auto_review?.denied) {
    return <AutoReviewDeniedRow payload={payload} onResolve={onResolve} className={className} />;
  }
  return (
    <ToolApprovalCard
      payload={payload}
      onResolve={onResolve}
      onCancel={onCancel}
      className={className}
    />
  );
}

/** The setup a launch starts: its title, step progress and budget (SKY-1164). */
function LaunchSetupSummary({ summary }: { summary: SetupSummary }) {
  const progress = formatMsg("agent.tool.setup_card.progress", {
    done: summary.done,
    total: summary.total,
  });
  const budget = summary.budgetUncapped
    ? msg("agent.approval.setup_budget_uncapped")
    : summary.budgetCents === null
      ? null
      : formatMsg("agent.approval.setup_budget", {
          amount: formatCentsUsd(summary.budgetCents, getActiveIntlLocale()),
        });
  return (
    <div className="mb-1.5 flex flex-col gap-0.5 px-2 pt-1 text-[0.75rem]">
      {summary.title && (
        <span dir={titleDir(summary.title)} className="truncate font-medium text-foreground">
          {summary.title}
        </span>
      )}
      <span className="text-muted-foreground">{progress}</span>
      {budget && <span className="text-muted-foreground">{budget}</span>}
    </div>
  );
}

// A local CLI's own approval names what it asks for; its icon follows that kind.
const KIND_ICONS: Partial<Record<ApprovalKind, ApprovalShellIcon>> = {
  command: TerminalWindow,
  file_change: PencilSimple,
  file_read: FileCode,
  mcp_tool: Plug,
};

type ApprovalShellIcon = React.ComponentProps<typeof ApprovalShell>["icon"];

function ToolApprovalCard({ payload, onResolve, onCancel, className }: ApprovalCardProps) {
  const meta = getToolMeta(payload.tool);
  const summary = useWizardStateOptional()?.setupSummary ?? null;
  // The CLI's detail (the command, the file) comes first, keyed by its kind.
  const entries: Array<[string, unknown]> = [
    ...(payload.detail ? [[payload.kind ?? "detail", payload.detail] as [string, unknown]] : []),
    ...Object.entries(payload.arguments ?? {}),
  ];
  const writes = payload.kind === "command" || payload.kind === "file_change";
  const severity = writes && meta.severity === "info" ? "warning" : meta.severity;
  return (
    <ApprovalShell
      icon={(payload.kind && KIND_ICONS[payload.kind]) || meta.icon}
      title={payload.title || meta.title}
      entries={entries}
      styles={SEVERITY_STYLES[severity]}
      className={className}
    >
      {payload.tool === "launch_optimization" && summary && (
        <LaunchSetupSummary summary={summary} />
      )}
      {payload.reason?.trim() && (
        <p
          dir="auto"
          className="mb-1.5 px-2 pt-1 text-[0.75rem] text-muted-foreground"
          data-testid="approval-reason"
        >
          {payload.reason}
        </p>
      )}
      {/* A CLI that cannot remember the choice for the chat gets no "for this chat" answer. */}
      <ApprovalChoices
        allowLabel={meta.confirmLabel}
        chatRule={payload.chat_rule === true && payload.session_scope !== false}
        // A local CLI's approval carries its kind; its answers read as T3 Code's.
        chatLabel={payload.kind ? msg("agent.approval.allow_session") : undefined}
        chatWarning={payload.session_warning}
        onResolve={onResolve}
        onCancel={payload.kind ? onCancel : undefined}
      />
    </ApprovalShell>
  );
}
