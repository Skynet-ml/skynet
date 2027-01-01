"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, useEngineRead } from "@/features/local-engine";
import type { ToolApproval } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { ShieldCheck } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { RemovableRow, RowList } from "@/shared/ui/list-motion";
import { Button } from "@/shared/ui/primitives/button";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SettingsHeading } from "@/shared/ui/settings-row";
import { PairedFields } from "@/shared/ui/paired-may";

const read = () => engineCall<readonly ToolApproval[]>("mcp", "approvals");
const keyOf = ({ project, account, server, tool }: ToolApproval) =>
  JSON.stringify([project, account, server, tool]);

/** The tools of the app that the user let Codex always use. Nothing while there are none. */
export function CodexApprovals() {
  const { shown, data, failed, refreshing, reload } = useEngineRead(read);
  const [left, setLeft] = React.useState<readonly ToolApproval[] | null>(null);
  const [busy, setBusy] = React.useState(false);
  React.useEffect(() => setLeft(null), [data]);
  const approvals = left ?? data ?? [];
  if (!shown || (!failed && approvals.length === 0)) return null;

  const revoke = async (taken: readonly ToolApproval[]) => {
    setBusy(true);
    try {
      const ids = taken.map(({ project, account, server, tool }) => ({ project, account, server, tool }));
      setLeft(await engineCall<readonly ToolApproval[]>("mcp", "revokeApprovals", ids));
    } catch {
      toast.error(msg("connectors.codex_approvals.revoke_failed"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section aria-labelledby="codex-approvals" className="flex flex-col gap-2">
      <div className="flex items-center justify-between gap-4">
        <SettingsHeading icon={ShieldCheck} id="codex-approvals">
          {msg("connectors.codex_approvals.title")}
        </SettingsHeading>
        <PairedFields call="POST /local/engine/v1/mcp/revokeApprovals">
          {approvals.length > 1 && (
            <Button size="sm" variant="ghost" disabled={busy} onClick={() => void revoke(approvals)}>
              {msg("connectors.codex_approvals.revoke_all")}
            </Button>
          )}
        </PairedFields>
      </div>
      {failed && approvals.length === 0 ? (
        <InlineErrorRow
          message={msg("connectors.codex_approvals.failed")}
          action={
            <RetryIconButton
              label={msg("connectors.retry")}
              loading={refreshing}
              onClick={() => void reload()}
            />
          }
        />
      ) : (
        <PairedFields call="POST /local/engine/v1/mcp/revokeApprovals">
          <RowList className="flex flex-col divide-y divide-border/40">
            {approvals.map((approval) => (
              <RemovableRow key={keyOf(approval)}>
                <div className="flex items-center justify-between gap-4 py-2">
                  <div className="flex min-w-0 flex-col gap-0.5">
                    <bdi className="truncate text-sm">{approval.tool}</bdi>
                    <span className="truncate text-xs text-muted-foreground">
                      <bdi>
                        {approval.folder.split("/").findLast(Boolean) ??
                          msg("connectors.codex_approvals.folder_gone")}
                      </bdi>
                      {approval.accountName && (
                        <>
                          {" · "}
                          <bdi>{approval.accountName}</bdi>
                        </>
                      )}
                    </span>
                  </div>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={busy}
                    aria-label={msg("connectors.codex_approvals.revoke_tool", { tool: approval.tool })}
                    onClick={() => void revoke([approval])}
                  >
                    {msg("connectors.codex_approvals.revoke")}
                  </Button>
                </div>
              </RemovableRow>
            ))}
          </RowList>
        </PairedFields>
      )}
    </section>
  );
}
