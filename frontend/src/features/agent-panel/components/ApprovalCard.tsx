"use client";

import { titleDir } from "@/features/artifacts";
import { formatCentsUsd } from "@/features/billing";
import { formatMsg, msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";

import { ApprovalChoices } from "./ApprovalChoices";
import { ApprovalShell, SEVERITY_STYLES } from "./ApprovalShell";
import { AutoReviewDeniedRow } from "./AutoReviewDeniedRow";
import { FolderAccessCard } from "./FolderRequestCard";
import { SecretRequestCard } from "./SecretRequestCard";
import { useWizardStateOptional, type SetupSummary } from "../hooks/use-wizard-state";
import { getToolMeta } from "../lib/tool-meta";
import type { ApprovalChoice, PendingApprovalPayload } from "../lib/types";

interface ApprovalCardProps {
  payload: PendingApprovalPayload;
  onResolve: (approved: boolean, choice?: ApprovalChoice) => void | Promise<void>;
  className?: string;
}

/**
 * Approval prompt rendered inline in the chat thread when the agent is
 * about to run a gated MCP tool. Translates the technical tool name and
 * arguments into Hebrew plain-language copy. The header shows the title
 * only and opens the raw arguments (SKY-799).
 */
export function ApprovalCard({ payload, onResolve, className }: ApprovalCardProps) {
  if (payload.tool === "request_secret") {
    return <SecretRequestCard payload={payload} onResolve={onResolve} className={className} />;
  }
  // A switch to a folder through set_environment opens a folder of the user's too, so it asks the same way.
  const folderSwitch =
    payload.tool === "set_environment" && String(payload.arguments?.kind ?? "").trim().toLowerCase() === "folder";
  if ((payload.tool === "use_folder" || folderSwitch) && !payload.auto_review?.denied) {
    return <FolderAccessCard payload={payload} onResolve={onResolve} className={className} />;
  }
  if (payload.auto_review?.denied) {
    return <AutoReviewDeniedRow payload={payload} onResolve={onResolve} className={className} />;
  }
  return <ToolApprovalCard payload={payload} onResolve={onResolve} className={className} />;
}

/** The setup a launch starts: its title, step progress and budget (SKY-1164). */
function LaunchSetupSummary({ summary }: { summary: SetupSummary }) {
  const progress = formatMsg("agent.tool.setup_card.progress", { done: summary.done, total: summary.total });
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

function ToolApprovalCard({ payload, onResolve, className }: ApprovalCardProps) {
  const meta = getToolMeta(payload.tool);
  const summary = useWizardStateOptional()?.setupSummary ?? null;
  return (
    <ApprovalShell
      icon={meta.icon}
      title={meta.title}
      entries={Object.entries(payload.arguments ?? {})}
      styles={SEVERITY_STYLES[meta.severity]}
      className={className}
    >
      {payload.tool === "launch_optimization" && summary && <LaunchSetupSummary summary={summary} />}
      <ApprovalChoices allowLabel={meta.confirmLabel} chatRule={payload.chat_rule === true} onResolve={onResolve} />
    </ApprovalShell>
  );
}
