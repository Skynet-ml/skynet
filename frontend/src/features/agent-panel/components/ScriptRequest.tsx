"use client";

import { codeOf } from "../lib/code-run";
import { approvalEntries, visibleText } from "../lib/exact-value";
import type { PendingApprovalPayload } from "../lib/types";

/** The arguments that the details list; a script's own text shows above the answers instead. */
export function withoutScript(payload: PendingApprovalPayload): Array<[string, unknown]> {
  const entries = approvalEntries(payload);
  if (payload.tool !== "run_code") return entries;
  // A value that the text above cannot show stays in the list.
  return entries.filter(
    ([key, value]) => !((key === "description" || key === "code") && typeof value === "string" && value),
  );
}

/** The script that waits for an answer: what it does and its whole code, so nobody approves unseen code. */
export function ScriptRequest({ payload }: { payload: PendingApprovalPayload }) {
  if (payload.tool !== "run_code") return null;
  const description = payload.arguments?.description;
  const code = codeOf(payload.arguments);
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
