"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, useEngineRead } from "@/features/local-engine";
import { ManagedRow } from "@/features/managed-policy";
import { prefetchResource } from "@/shared/hooks/use-cached-resource";
import { formatMsg, msg } from "@/shared/lib/messages";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Switch } from "@/shared/ui/primitives/switch";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { PairedFields } from "@/shared/ui/paired-may";

// Every row of the list asks at once, so they share one read.
const read = () =>
  prefetchResource("engine:agent-servers-off", () =>
    engineCall<readonly string[]>("mcp", "agentServersOff"),
  );
/** Two CLIs can name one server, and one switch is for both rows. */
const rows = new Set<(off: readonly string[]) => void>();

/** Whether the agents may use the copy of a server in a CLI's own file. Nothing without the engine. */
export function AgentServerSwitch({ name, locked }: { name: string; locked: boolean }) {
  const { shown, data, failed, refreshing, reload } = useEngineRead(read);
  const [saved, setSaved] = React.useState<readonly string[] | null>(null);
  const [saving, setSaving] = React.useState(false);
  React.useEffect(() => setSaved(null), [data]);
  React.useEffect(() => {
    rows.add(setSaved);
    return () => void rows.delete(setSaved);
  }, []);
  const off = saved ?? data;
  if (!shown) return null;
  if (failed && !off) {
    return (
      <InlineErrorRow
        className="mt-2"
        message={msg("connectors.engine_mcp.agents_failed")}
        action={
          <RetryIconButton
            label={msg("connectors.retry")}
            loading={refreshing}
            onClick={() => void reload()}
          />
        }
      />
    );
  }
  const change = async (on: boolean) => {
    setSaving(true);
    try {
      const next = await engineCall<readonly string[]>("mcp", "setAgentServer", name, on);
      rows.forEach((show) => show(next));
    } catch {
      toast.error(msg("connectors.toast.failed"), { position: "top-center" });
    } finally {
      setSaving(false);
    }
  };
  if (!off) return null;
  return (
    <ManagedRow paths={["disabledAgentMcpServers"]}>
      <div className="mt-2 flex items-center justify-between gap-3 border-t border-border/50 pt-2">
        <span className="text-xs text-muted-foreground">{msg("connectors.engine_mcp.agents")}</span>
        <PairedFields call="POST /local/engine/v1/mcp/setAgentServer">
          <Switch
            checked={!off.includes(name)}
            disabled={saving || locked}
            onCheckedChange={(on) => void change(on)}
            aria-label={formatMsg("connectors.engine_mcp.use", { name })}
            className="mx-1"
          />
        </PairedFields>
      </div>
    </ManagedRow>
  );
}
