"use client";

import { useEffect, useState } from "react";

import { fetchWithAuthRetry } from "@/shared/lib/api";
import { formatBytes } from "@/shared/lib/formatters";
import { msg } from "@/shared/lib/messages";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";
import { InlineWarningRow } from "@/shared/ui/inline-warning-row";
import { Button } from "@/shared/ui/primitives/button";
import {
  hideWarning,
  readHidden,
  shownWarnings,
  storeHidden,
  type HostWarning,
} from "../lib/host-notice";

const POLL_MS = 10_000;
const GIB = 1024 ** 3;

const HIDE_CHOICES = [
  ["clear", "localUsage.host.hideClear"],
  ["hour", "localUsage.host.hideHour"],
  ["tomorrow", "localUsage.host.hideTomorrow"],
] as const;

/** Warns before this Mac runs out of disk space or memory. Renders nothing while all is well. */
export function HostNotice() {
  const [{ warnings, at }, setLook] = useState<{ warnings: readonly HostWarning[]; at: number }>({
    warnings: [],
    at: 0,
  });
  const [hidden, setHidden] = useState(readHidden);

  useEffect(() => {
    if (!isLocalMode()) return;
    let gone = false;
    const look = async () => {
      try {
        const res = await fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}/local/host-warnings`, {
          method: "GET",
        });
        const next = res.ok ? ((await res.json()) as { warnings?: HostWarning[] }).warnings : null;
        if (!gone) setLook({ warnings: next ?? [], at: Date.now() });
      } catch {
        // An old measurement is not a warning about now.
        if (!gone) setLook({ warnings: [], at: Date.now() });
      }
    };
    void look();
    const timer = setInterval(() => void look(), POLL_MS);
    return () => {
      gone = true;
      clearInterval(timer);
    };
  }, []);

  return shownWarnings(warnings, hidden, at).map((warning) => (
    <InlineWarningRow
      key={warning.kind}
      title={msg(warning.kind === "disk" ? "localUsage.host.disk" : "localUsage.host.memory")}
      message={
        <>
          <p>
            {warning.kind === "disk"
              ? msg("localUsage.host.diskText", { free: formatBytes(warning.bytes) })
              : msg("localUsage.host.memoryText", {
                  // Whole gigabytes: a screen reader reads each change of this text.
                  used: formatBytes(Math.round(warning.bytes / GIB) * GIB),
                })}
          </p>
          <div className="mt-1 flex flex-wrap items-center gap-1">
            <span>{msg("localUsage.host.hide")}</span>
            {HIDE_CHOICES.map(([choice, label]) => (
              <Button
                key={choice}
                size="xs"
                variant="ghost"
                onClick={() => {
                  const next = hideWarning(readHidden(), warning, choice, Date.now());
                  storeHidden(next);
                  setHidden(next);
                }}
              >
                {msg(label)}
              </Button>
            ))}
          </div>
        </>
      }
    />
  ));
}
