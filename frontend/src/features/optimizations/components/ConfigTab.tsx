"use client";

import type { OptimizationPayloadResponse, OptimizationStatusResponse } from "@/shared/types/api";
import type { ApiSource } from "@/shared/lib/api-route";
import { BlackboxConfigCard } from "./BlackboxConfig";

/**
 * Every setting the run was submitted with. Nothing here is gated on advanced
 * mode: the tab is the record of what actually ran.
 */
export function ConfigTab({
  job,
  payload,
  source,
}: {
  job: OptimizationStatusResponse;
  payload: OptimizationPayloadResponse | null;
  source?: ApiSource;
}) {
  return (
    <BlackboxConfigCard
      job={job}
      payload={(payload?.payload ?? {}) as Record<string, unknown>}
      source={source}
    />
  );
}
