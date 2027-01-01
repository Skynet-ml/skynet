"use client";

import { engineCall, useEngineRead } from "@/features/local-engine";
import type { WrappedReport as EngineReport } from "@/features/local-engine/types";
import { WRAPPED_YEAR, type WrappedReport } from "../types";
import { CursorUsageSwitch } from "./CursorUsageSwitch";
import { WrappedEntry } from "./WrappedEntry";

const readYear = () =>
  // The engine gives read-only lists; the slides only read them.
  engineCall<EngineReport>(
    "wrapped",
    "read",
    Intl.DateTimeFormat().resolvedOptions().timeZone,
  ) as Promise<WrappedReport>;

/** The year of the chats that the engine ran on this computer. Shows nothing without the engine. */
export function WrappedSection() {
  const { shown, data, failed, refreshing, reload } = useEngineRead(readYear);
  if (!shown) return null;
  return (
    <>
      <WrappedEntry
        year={data?.year ?? WRAPPED_YEAR}
        report={data}
        failed={failed}
        retrying={refreshing}
        onRetry={() => void reload()}
      />
      <CursorUsageSwitch onChanged={() => void reload()} />
    </>
  );
}
