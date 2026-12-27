import type * as React from "react";

import { msg } from "@/shared/lib/messages";

import type { PullRequestApproval } from "../lib/types";

const BOX = "overflow-auto whitespace-pre-wrap break-all rounded bg-muted/50 px-2 py-1 font-mono text-foreground";

/** One labelled part of the card. */
function Part({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0">{children}</dd>
    </div>
  );
}

/**
 * Show what an approval sends to GitHub. The agent, or text in the repository that steers it,
 * writes the title, the body, the file names and the diff. So each has its own element, and a
 * wrapped line cannot pass for another part. The target and the files come first.
 *
 * Args:
 *   pull: The change; the server already shows its hidden characters as codes.
 */
export function PullRequestDetails({ pull }: { pull: PullRequestApproval }) {
  return (
    <dl className="mb-1.5 space-y-1.5 px-2 pt-1 text-[0.75rem]" data-testid="approval-pull-request">
      <Part label={msg("submit.blackbox.repo.repository_label")}>
        <bdi className="break-all">{pull.repository}</bdi>
      </Part>
      <Part label={msg("submit.blackbox.repo.branch_label")}>
        <bdi className="break-all">{pull.branch}</bdi>
      </Part>
      <Part label={msg("agent.approval.pull.base")}>
        <bdi className="break-all">{pull.base}</bdi>
      </Part>
      <Part label={msg("submit.agentic_ide.review.changed_files")}>
        <ul dir="ltr" tabIndex={0} className="max-h-40 divide-y divide-border overflow-auto rounded bg-muted/50 px-2 font-mono">
          {pull.files.map((file) => (
            <li key={file.path} className="flex gap-3 py-1">
              <span className="w-32 shrink-0 text-muted-foreground">{`${file.change} ${file.note}`}</span>
              <bdi dir="ltr" className="min-w-0 whitespace-pre-wrap break-all">
                {file.path}
              </bdi>
            </li>
          ))}
        </ul>
      </Part>
      <Part label={msg("agent.approval.pull.title")}>
        <p dir="auto" className={BOX}>
          {pull.title}
        </p>
      </Part>
      {pull.body && (
        <Part label={msg("auto.features.agent.panel.lib.entry.row.literal.21")}>
          <div dir="auto" tabIndex={0} className={`max-h-40 ${BOX}`}>
            {pull.body}
          </div>
        </Part>
      )}
      <Part label={msg("submit.agentic_ide.review.diff")}>
        {pull.truncated && (
          <p className="mb-1 font-medium text-foreground" data-testid="approval-diff-truncated">
            {msg("agent.approval.diff_truncated")}
          </p>
        )}
        <pre dir="ltr" tabIndex={0} className={`max-h-80 ${BOX}`}>
          {pull.diff}
        </pre>
      </Part>
    </dl>
  );
}
