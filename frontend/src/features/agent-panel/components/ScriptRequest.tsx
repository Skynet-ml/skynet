"use client";

import { codeOf } from "../lib/code-run";
import { approvalEntries, visibleText } from "../lib/exact-value";
import type { PendingApprovalPayload } from "../lib/types";

/**
 * The command of `exec_command`, exactly as the tool gets it; a CLI's own detail already shows it.
 * The commands of other tools stay in the details.
 */
function commandOf({ tool, detail, arguments: args }: PendingApprovalPayload): string {
  return tool === "exec_command" && !detail && typeof args?.cmd === "string" && args.cmd.trim() ? args.cmd : "";
}

/** The arguments that the details list; the text of a script or a command shows above the answers instead. */
export function withoutScript(payload: PendingApprovalPayload): Array<[string, unknown]> {
  const entries = approvalEntries(payload);
  if (commandOf(payload)) return entries.filter(([key]) => key !== "cmd");
  if (payload.tool !== "run_code") return entries;
  // A value that the text above cannot show stays in the list.
  return entries.filter(
    ([key, value]) => !((key === "description" || key === "code") && typeof value === "string" && value),
  );
}

/** The script of `run_code` or the command of `exec_command` that waits for an answer: what it does and its whole code. */
export function ScriptRequest({ payload }: { payload: PendingApprovalPayload }) {
  const command = commandOf(payload);
  if (payload.tool !== "run_code" && !command) return null;
  const description = command ? null : payload.arguments?.description;
  const code = command || codeOf(payload.arguments);
  return (
    <>
      {typeof description === "string" && description && (
        <p dir="auto" className="mb-1.5 px-2 pt-1 text-[0.75rem] text-foreground">
          {visibleText(description)}
        </p>
      )}
      {code && (
        <pre
          dir="ltr"
          tabIndex={0}
          className="mb-1.5 max-h-40 overflow-auto whitespace-pre-wrap break-all rounded bg-muted/50 px-2 py-1 font-mono text-[0.75rem] text-foreground"
          data-testid="approval-detail"
        >
          {visibleText(code)}
        </pre>
      )}
    </>
  );
}
