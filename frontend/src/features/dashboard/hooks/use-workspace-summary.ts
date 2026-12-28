"use client";

import { useEffect, useState } from "react";
import { useSession } from "next-auth/react";
import {
  listDatasetEntries,
  listDatasets,
  setApiAuthToken,
  type DatasetSummary,
  type DatasetUsageMeter,
} from "@/shared/lib/api";

const RECENT_LIMIT = 2;

interface WorkspaceDatasetsSummary {
  total: number;
  recent: DatasetSummary[];
}

export interface WorkspaceSummary {
  datasets: WorkspaceDatasetsSummary | null;
  loading: boolean;
  usage: DatasetUsageMeter | null;
  usageLoading: boolean;
}

function byRecency(a: { updated_at: string }, b: { updated_at: string }): number {
  return b.updated_at.localeCompare(a.updated_at);
}

/**
 * Fetch the light workspace summary the dashboard strip renders: the dataset
 * library (the balance comes from the shared BalanceProvider, which the header
 * chip already keeps warm). The list is a cheap call. The storage meter needs a
 * full storage scan, so it comes on its own and never holds the list. Both fail
 * soft to null so an outage never blanks the other cards.
 */
export function useWorkspaceSummary(): WorkspaceSummary {
  const { data: session, status } = useSession();
  const [datasets, setDatasets] = useState<WorkspaceDatasetsSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [usage, setUsage] = useState<DatasetUsageMeter | null>(null);
  const [usageLoading, setUsageLoading] = useState(true);

  const token = session?.backendAccessToken;
  const hasToken = Boolean(token);
  // Declared before the fetch effect so the bearer is installed first on mount
  // (child effects run before ApiAuthTokenBridge's). Keyed on the token value
  // so a rotated token is picked up without re-fetching the summary below.
  useEffect(() => {
    if (token) setApiAuthToken(token);
  }, [token]);

  // Every NextAuth session refetch mints a fresh backend JWT (new iat/jti), so
  // keying this on the token *value* re-pulled the list on each rotation
  // (twice during dev hydration). The data does not depend on which token
  // signed the request, so only re-run when auth state actually changes.
  useEffect(() => {
    if (status === "loading") return;
    let cancelled = false;
    void (async () => {
      try {
        const library = await listDatasetEntries();
        if (cancelled) return;
        setDatasets({
          total: library.datasets.length,
          recent: [...library.datasets].sort(byRecency).slice(0, RECENT_LIMIT),
        });
      } catch {
        // Fail soft: the datasets card stays empty instead of blanking the strip.
      }
      if (!cancelled) setLoading(false);
    })();
    void (async () => {
      const library = await listDatasets().catch(() => null);
      if (cancelled) return;
      if (library) setUsage(library.usage);
      setUsageLoading(false);
    })();
    return () => {
      cancelled = true;
    };
  }, [status, hasToken]);

  return { datasets, loading, usage, usageLoading };
}
