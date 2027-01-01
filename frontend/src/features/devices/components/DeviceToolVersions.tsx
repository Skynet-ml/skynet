"use client";

import * as React from "react";

import { engineCall } from "@/features/local-engine";
import type { DeviceHost } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { ArrowsClockwise, Wrench } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SettingsHeading, SettingsRow } from "@/shared/ui/settings-row";
import { usePairedMay } from "@/shared/hooks/use-paired-may";

import { deviceActionFailed } from "../hooks/use-devices";

const TOOLS = ["hub", "agent"] as const;

/** The versions of the two helper programs that every place with devices runs. */
export function DeviceToolVersions({ hosts, canUpdate }: { hosts: readonly DeviceHost[]; canUpdate: boolean }) {
  const [busy, setBusy] = React.useState(false);
  const may = usePairedMay("POST /local/engine/v1/deviceHosts/updateTool");
  const run = React.useCallback(async (work: () => Promise<void>) => {
    setBusy(true);
    try {
      await work();
    } catch {
      deviceActionFailed();
    } finally {
      setBusy(false);
    }
  }, []);
  const inspect = () => run(() => engineCall<void>("deviceHosts", "inspectTools"));
  const known = hosts.filter((host) => host.tools);
  return (
    <section className="flex flex-col py-3">
      <div className="flex min-h-8 items-center">
        <SettingsHeading icon={Wrench}>{msg("devices.versions")}</SettingsHeading>
        <RetryIconButton
          label={msg("devices.versions_check")}
          icon={ArrowsClockwise}
          onClick={() => void inspect()}
          disabled={busy}
        />
      </div>
      <div className="flex flex-col ps-7">
        <p className="text-xs text-muted-foreground">
          {msg(known.length === 0 ? "devices.versions_unknown" : "devices.versions_hint")}
        </p>
        {known.flatMap((host) =>
          TOOLS.map((tool) => {
            const version = host.tools?.[tool];
            if (!version) return null;
            const now = version.runningVersion ?? version.installedVersions.at(-1) ?? null;
            const old = now !== version.requiredVersion;
            return (
              <SettingsRow
                key={`${host.id}-${tool}`}
                label={msg(`devices.version_${tool}`)}
                description={
                  <>
                    <bdi>{host.kind === "local" ? msg("devices.on_this_computer") : host.name}</bdi>
                    {" · "}
                    {now === null
                      ? msg("devices.version_none", { needed: version.requiredVersion })
                      : old
                        ? msg("devices.version_old", { now, needed: version.requiredVersion })
                        : msg("devices.version_now", { now })}
                  </>
                }
                inline
              >
                {host.kind === "local" && old && canUpdate && (
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={busy || !may}
                    onClick={() =>
                      void run(async () => {
                        await engineCall<void>("deviceHosts", "updateTool", tool);
                        await engineCall<void>("deviceHosts", "inspectTools");
                      })
                    }
                  >
                    {msg("devices.version_update")}
                  </Button>
                )}
              </SettingsRow>
            );
          }),
        )}
      </div>
    </section>
  );
}
