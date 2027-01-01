"use client";

import * as React from "react";

import { engineCall } from "@/features/local-engine";
import { msg } from "@/shared/lib/messages";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { SettingsRow } from "@/shared/ui/settings-row";
import { PairedFields } from "@/shared/ui/paired-may";
import type { TokenReport } from "../lib/token-usage";

type Request = NonNullable<TokenReport["access_requests"]>[number];

// Brand names, and what the engine reads after the user allows it.
const AGENTS: Record<string, { name: string; reads: "history" | "limits" | "ask" }> = {
  claudeAgent: { name: "Claude Code", reads: "limits" },
  codex: { name: "Codex", reads: "history" },
  antigravity: { name: "Antigravity", reads: "limits" },
  grok: { name: "Grok Build", reads: "limits" },
  opencode: { name: "OpenCode", reads: "limits" },
  cursor: { name: "Cursor", reads: "ask" },
  pi: { name: "Pi", reads: "history" },
  muse: { name: "Muse", reads: "history" },
  githubCopilot: { name: "GitHub Copilot", reads: "history" },
};

/**
 * The accounts that the chat engine does not count until the user decides. `onChanged` runs after each
 * choice, because the report and this list change with it.
 */
export function UsageAccess({
  requests,
  onChanged,
}: {
  requests: readonly Request[];
  onChanged: () => void;
}) {
  const [busy, setBusy] = React.useState<string | null>(null);
  const [failed, setFailed] = React.useState(false);
  const [decided, setDecided] = React.useState<ReadonlySet<string>>(new Set());
  const open = requests.filter(({ account, driver }) => AGENTS[driver] && !decided.has(account));
  if (open.length === 0 && !failed) return null;
  const choose = async (account: string, access: "allowed" | "denied") => {
    setBusy(account);
    setFailed(false);
    try {
      await engineCall("providers", "setUsageAccess", account, access);
      // The next report takes a moment, and the row must not ask again until then.
      setDecided((before) => new Set(before).add(account));
      onChanged();
    } catch {
      setFailed(true);
    } finally {
      setBusy(null);
    }
  };
  return (
    <div className="flex flex-col">
      {open.map(({ account, driver, folders }) => {
        const agent = AGENTS[driver]!;
        // The first account has the driver's own id, so only another account needs its id on screen.
        const cli = account === driver ? agent.name : `${agent.name} (${account})`;
        const title = msg("localUsage.access.title", { cli });
        return (
          <SettingsRow
            key={account}
            label={title}
            description={msg(`localUsage.access.${agent.reads}`, {
              cli: agent.name,
              folder: folders.join(", "),
            })}
          >
            <PairedFields call="POST /local/engine/v1/providers/setUsageAccess">
              <div role="group" aria-label={title} className="flex shrink-0 gap-2">
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={busy !== null}
                  onClick={() => void choose(account, "denied")}
                >
                  {msg("localUsage.access.deny")}
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={busy !== null}
                  aria-busy={busy === account}
                  onClick={() => void choose(account, "allowed")}
                >
                  {msg("localUsage.access.allow")}
                </Button>
              </div>
            </PairedFields>
          </SettingsRow>
        );
      })}
      {failed && <InlineErrorRow message={msg("localUsage.access.failed")} />}
    </div>
  );
}
