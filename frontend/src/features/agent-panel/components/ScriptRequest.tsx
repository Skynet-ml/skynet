"use client";

import { codeOf } from "../lib/code-run";
import type { PendingApprovalPayload } from "../lib/types";

/** The arguments that the details list; a script's own text shows above the answers instead. */
export function withoutScript(payload: PendingApprovalPayload): Array<[string, unknown]> {
  const entries = Object.entries(payload.arguments ?? {});
  if (payload.tool !== "run_code") return entries;
  return entries.filter(([key]) => key !== "description" && key !== "code");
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
          {description}
        </p>
      )}
      {code && (
        <pre
          dir="ltr"
          tabIndex={0}
          className="mb-1.5 max-h-40 overflow-auto whitespace-pre-wrap break-all rounded bg-muted/50 px-2 py-1 font-mono text-[0.75rem] text-foreground"
          data-testid="approval-detail"
        >
          {code}
        </pre>
      )}
    </>
  );
}
