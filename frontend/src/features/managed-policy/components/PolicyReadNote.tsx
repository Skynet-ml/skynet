"use client";

import { useState, useSyncExternalStore } from "react";

import { msg } from "@/shared/lib/messages";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { policyFailed, retryPolicy, watchPolicy } from "../lib/policy-store";

/** One line above the settings when the policy could not be read, because a locked row then looks free. */
export function PolicyReadNote() {
  const failed = useSyncExternalStore(watchPolicy, policyFailed, () => false);
  const [busy, setBusy] = useState(false);
  if (!failed) return null;
  return (
    <InlineErrorRow
      message={msg("managed_policy.read_failed")}
      className="mb-4"
      action={
        <RetryIconButton
          label={msg("local_providers.retry")}
          disabled={busy}
          onClick={() => {
            setBusy(true);
            void retryPolicy().finally(() => setBusy(false));
          }}
        />
      }
    />
  );
}
