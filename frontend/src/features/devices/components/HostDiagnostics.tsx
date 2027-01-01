"use client";

import * as React from "react";

import { engineCall } from "@/features/local-engine";
import type { DeviceHost } from "@/features/local-engine/types";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { msg } from "@/shared/lib/messages";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { usePairedMay } from "@/shared/hooks/use-paired-may";

import { deviceActionFailed } from "../hooks/use-devices";

/** What the programs of a host said, in their own words. It stays closed until the user asks for it. */
export function HostDetail({ detail }: { detail: string }) {
  return (
    <details className="text-start text-xs text-muted-foreground">
      <summary className="cursor-pointer">{msg("review_guides.details")}</summary>
      <pre
        dir="ltr"
        className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap break-words text-left font-mono"
      >
        {detail}
      </pre>
    </details>
  );
}

const keyOf = ({ id, detail }: DeviceHost) => `${id}:${detail}`;

/** One notice for each host that is ready but reported a problem, so its list of devices may miss some. */
export function HostWarnings({ hosts }: { hosts: readonly DeviceHost[] }) {
  const [closed, setClosed] = React.useState<ReadonlySet<string>>(new Set());
  const may = usePairedMay("POST /local/engine/v1/deviceHosts/retry");
  return hosts.map((host) => {
    const { id, name, kind, status, detail, incomplete } = host;
    if (status !== "ready" || !detail || closed.has(keyOf(host))) return null;
    return (
      <InlineErrorRow
        key={id}
        className="mb-3"
        title={
          incomplete
            ? msg("devices.host_incomplete", {
                platforms: new Intl.ListFormat(getActiveIntlLocale()).format(
                  incomplete.map((platform) => msg(`devices.platform_${platform}`)),
                ),
              })
            : msg("devices.host_warning")
        }
        message={
          <>
            {kind !== "local" && <bdi>{name}</bdi>}
            <HostDetail detail={detail} />
          </>
        }
        action={
          <Button
            variant="outline"
            size="xs"
            disabled={!may}
            onClick={() => void engineCall<void>("deviceHosts", "retry", id).catch(deviceActionFailed)}
          >
            {msg("devices.retry")}
          </Button>
        }
        onDismiss={() => setClosed((keys) => new Set(keys).add(keyOf(host)))}
      />
    );
  });
}
