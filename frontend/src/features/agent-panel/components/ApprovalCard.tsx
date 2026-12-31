"use client";

import type * as React from "react";
import { titleDir } from "@/features/artifacts";
import { formatCentsUsd } from "@/features/billing";
import { CHAT_MODE_LABEL, knownChatMode } from "@/shared/lib/chat-mode";
import { formatMsg, msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { FileCode, PencilSimple, Plug, TerminalWindow } from "@/shared/ui/icons";

import { ApprovalChoices, type Option } from "./ApprovalChoices";
import { ApprovalShell, SEVERITY_STYLES } from "./ApprovalShell";
import { McpCallNames } from "./McpCallNames";
import { ScriptRequest, withoutScript } from "./ScriptRequest";
import { AutoReviewDeniedRow } from "./AutoReviewDeniedRow";
import { CommandAccess } from "./CommandAccess";
import { FolderAccessCard } from "./FolderRequestCard";
import { PullRequestDetails } from "./PullRequestDetails";
import { nextText, repeatText } from "./ScheduleItem";
import { ChatSecretCard } from "./ChatSecretCard";
import { SecretRequestCard } from "./SecretRequestCard";
import { useWizardStateOptional, type SetupSummary } from "../hooks/use-wizard-state";
import { visibleText } from "../lib/exact-value";
import { getApprovalTitle, getToolMeta } from "../lib/tool-meta";
import type {
  ApprovalChoice,
  ApprovalKind,
  ApprovalOffer,
  PendingApprovalPayload,
  ScheduleApproval,
} from "../lib/types";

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
    // Only a call that names an account secret saves on the account; a CLI chat's own request has a label.
    const Card = !payload.arguments?.name && payload.arguments?.label ? ChatSecretCard : SecretRequestCard;
    return <Card payload={payload} onResolve={onResolve} className={className} />;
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
  return <ToolApprovalCard payload={payload} onResolve={onResolve} onCancel={onCancel} className={className} />;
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
        <span dir={titleDir(summary.title)} className="break-words font-medium text-foreground">
          {summary.title}
        </span>
      )}
      <span className="text-muted-foreground">{progress}</span>
      {budget && <span className="text-muted-foreground">{budget}</span>}
    </div>
  );
}

/** The schedule a call is about: its name, the chat it runs in and the rights of its runs. */
function ScheduleSummary({ schedule }: { schedule: ScheduleApproval }) {
  const mode = knownChatMode(schedule.trust_mode);
  const { plan } = schedule;
  // A loop's next run moves with the time of the answer, so only a fixed time shows. The
  // words of a one-time run hold its time.
  const when = plan?.kind === "calendar" ? plan.next_at : null;
  return (
    <div
      className="mb-1.5 flex flex-col gap-0.5 px-2 pt-1 text-[0.75rem]"
      data-testid="approval-schedule"
    >
      {schedule.title && (
        <span dir={titleDir(schedule.title)} className="truncate font-medium text-foreground">
          {schedule.title}
        </span>
      )}
      {plan && (
        <>
          <span className="text-foreground">
            {repeatText(plan)}
            {plan.target === "new_chat" && ` · ${msg("chat_schedule.new_chat")}`}
          </span>
          {when && <span className="text-foreground">{nextText(when)}</span>}
          <span
            dir="auto"
            tabIndex={0}
            className="max-h-40 overflow-auto whitespace-pre-wrap break-words text-foreground"
          >
            {plan.prompt}
          </span>
        </>
      )}
      <span className="truncate text-muted-foreground">
        {schedule.this_chat || !schedule.chat_title
          ? msg("chat_schedule.approval_here")
          : formatMsg("chat_schedule.approval_chat", { title: schedule.chat_title })}
      </span>
      <span className="text-muted-foreground">
        {formatMsg("chat_schedule.approval_mode", {
          mode: mode ? CHAT_MODE_LABEL[mode]() : schedule.trust_mode,
        })}
      </span>
    </div>
  );
}

// A local CLI's approval offers its own choices; each maps to one of the card's rows.
const OFFER_ROWS: Record<ApprovalOffer, Option> = {
  accept: "once",
  accept_for_session: "conversation",
  accept_always: "always",
  decline: "decline",
  cancel: "cancel",
};

// A local CLI that sends no title gets one by its kind, in the viewer's language.
const KIND_TITLES: Record<ApprovalKind, () => string> = {
  command: () => msg("agent.approval.kind.command"),
  file_change: () => msg("agent.approval.kind.file_change"),
  file_read: () => msg("agent.approval.kind.file_read"),
  mcp_tool: () => msg("agent.approval.kind.mcp_tool"),
  other: () => msg("agent.approval.kind.other"),
};

// A local CLI's approval names what it asks for; its icon follows that kind.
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
  // The CLI's detail (the command, the files) shows above the answers, as T3 Code shows it, so
  // nobody approves a command they did not see. An argument that repeats it, or the reason, word
  // for word is not listed again in the details.
  const detailKey = payload.detail ? (payload.kind ?? "detail") : null;
  const shownReason = Boolean(payload.reason?.trim());
  const pull = payload.pull_request;
  // A pull request's own details show its title and body with hidden characters made visible.
  const entries = (pull ? [] : withoutScript(payload)).filter(
    ([key, value]) =>
      !(key === detailKey && value === payload.detail) &&
      !(shownReason && key === "reason" && value === payload.reason),
  );
  const writes = payload.kind === "command" || payload.kind === "file_change";
  const severity = writes && meta.severity === "info" ? "warning" : meta.severity;
  return (
    <ApprovalShell
      icon={(payload.kind && KIND_ICONS[payload.kind]) || meta.icon}
      title={payload.title || (payload.kind ? KIND_TITLES[payload.kind]() : getApprovalTitle(payload.tool))}
      entries={entries}
      styles={SEVERITY_STYLES[severity]}
      className={className}
    >
      {payload.tool === "launch_optimization" && summary && <LaunchSetupSummary summary={summary} />}
      <ScriptRequest payload={payload} />
      <McpCallNames payload={payload} />
      {payload.schedule && <ScheduleSummary schedule={payload.schedule} />}
      {payload.tool === "open_draft_pull_request" && (
        <p className="mb-1.5 px-2 pt-1 text-[0.75rem] text-foreground" data-testid="approval-push-warning">
          {msg("agent.approval.push_runs_ci")}
        </p>
      )}
      {payload.tool === "allow_network_host" && (
        <div
          className="mb-1.5 flex flex-col gap-1 px-2 pt-1 text-[0.75rem] text-foreground"
          data-testid="approval-network-host"
        >
          <code dir="ltr" className="self-start font-mono wrap-anywhere">
            {String(payload.arguments?.host ?? "")}
          </code>
          <p dir="auto" className="wrap-anywhere">
            {formatMsg("agent.tool.allow_network_host.scope", {
              name: String(payload.arguments?.environment ?? ""),
            })}
          </p>
          {payload.arguments?.reason ? (
            <p dir="auto" className="text-muted-foreground wrap-anywhere">
              {String(payload.arguments.reason)}
            </p>
          ) : null}
        </div>
      )}
      {pull && <PullRequestDetails pull={pull} />}
      {payload.tool === "exec_command" && <CommandAccess args={payload.arguments} />}
      {payload.detail &&
        (payload.kind === "command" ? (
          // T3 keeps a long detail in a box that scrolls, and the keyboard can reach it.
          <pre
            dir="ltr"
            tabIndex={0}
            className="mb-1.5 max-h-40 overflow-auto whitespace-pre-wrap break-all rounded bg-muted/50 px-2 py-1 font-mono text-[0.75rem] text-foreground"
            data-testid="approval-detail"
          >
            {visibleText(payload.detail)}
          </pre>
        ) : (
          // Codex sends a file change or a permission request as one line for each item.
          <div
            dir="auto"
            tabIndex={0}
            className="mb-1.5 max-h-40 overflow-auto whitespace-pre-wrap break-all px-2 pt-1 text-[0.75rem] text-foreground"
            data-testid="approval-detail"
          >
            {visibleText(payload.detail)}
          </div>
        ))}
      {payload.reason && shownReason && (
        <p
          dir="auto"
          className="mb-1.5 whitespace-pre-wrap break-words px-2 pt-1 text-[0.75rem] text-muted-foreground"
          data-testid="approval-reason"
        >
          {visibleText(payload.reason)}
        </p>
      )}
      {/* A CLI that cannot remember the choice for the chat gets no "for this chat" answer. */}
      <ApprovalChoices
        allowLabel={payload.kind ? msg("agent.approval.approve") : meta.confirmLabel}
        // The local engine sends no `chat_rule`: its options say if the CLI remembers the choice.
        chatRule={
          (payload.chat_rule === true || payload.options?.includes("accept_for_session") === true) &&
          payload.session_scope !== false
        }
        // A local CLI's approval carries its kind; its answers read as T3 Code's.
        chatLabel={payload.kind ? msg("agent.approval.allow_session") : undefined}
        chatWarning={payload.session_warning}
        onResolve={onResolve}
        onCancel={payload.kind ? onCancel : undefined}
        // The CLI takes only the decision, so a note would reach no one.
        declineNote={!payload.kind}
        comment={payload.comment === true}
        offered={payload.options?.map((offer) => OFFER_ROWS[offer])}
      />
    </ApprovalShell>
  );
}
