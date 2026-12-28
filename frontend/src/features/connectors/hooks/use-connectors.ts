"use client";

import * as React from "react";
import {
  deleteMcpConnection,
  getConnectors,
  listMcpConnections,
  type ConnectorProvider,
  type ConnectorStatus,
  type McpClientApp,
  type McpConnection,
} from "@/shared/lib/api";
import { onLinkChange, wasLinked } from "@/shared/hooks/use-linked-account";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";

/** Fired when a connector changes (Connectors tab or wizard host link), so every open list reads it again. */
export const CONNECTORS_CHANGED_EVENT = "skynet:connectors-changed";

/** The app that a sign-in must come back to. */
export function mcpClientApp(): McpClientApp {
  if (!isLocalMode()) return "web";
  return getRuntimeEnv().appUrlScheme === "skynet-staging" ? "mac-staging" : "mac";
}

/** Loading/error/data shape returned by {@link useConnectors}. */
export interface UseConnectorsResult {
  connectors: ConnectorStatus[];
  /** The Hugging Face entry, or null before the first load. */
  huggingFace: ConnectorStatus | null;
  /** Look up one provider's entry, or null before the first load. */
  byProvider: (provider: ConnectorProvider) => ConnectorStatus | null;
  loading: boolean;
  error: boolean;
  /** The number of the current read; it goes up each time the list loads again. */
  request: number;
  /** Replace the list from a mutation response (save/remove echo the full list). */
  setConnectors: (connectors: ConnectorStatus[]) => void;
  refetch: () => void;
}

/**
 * Fetch the caller's connector links (one entry per supported provider).
 *
 * Args:
 *     enabled: When false the fetch is deferred — the import dialog reads the
 *         link state only once it opens.
 */
export function useConnectors(enabled = true): UseConnectorsResult {
  const [connectors, setConnectors] = React.useState<ConnectorStatus[]>([]);
  const [loading, setLoading] = React.useState(enabled);
  const [error, setError] = React.useState(false);
  const [nonce, setNonce] = React.useState(0);

  const refetch = React.useCallback(() => setNonce((n) => n + 1), []);

  React.useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    setLoading(true);
    setError(false);
    getConnectors()
      .then((res) => {
        if (!cancelled) setConnectors(res.connectors);
      })
      .catch(() => {
        if (!cancelled) setError(true);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [nonce, enabled]);

  React.useEffect(() => {
    if (!enabled) return;
    window.addEventListener(CONNECTORS_CHANGED_EVENT, refetch);
    return () => window.removeEventListener(CONNECTORS_CHANGED_EVENT, refetch);
  }, [enabled, refetch]);

  const huggingFace = React.useMemo(
    () => connectors.find((c) => c.provider === "huggingface") ?? null,
    [connectors],
  );

  const byProvider = React.useCallback(
    (provider: ConnectorProvider) => connectors.find((c) => c.provider === provider) ?? null,
    [connectors],
  );

  return {
    connectors,
    huggingFace,
    byProvider,
    loading,
    error,
    request: nonce,
    setConnectors,
    refetch,
  };
}

/** Loading/error/data shape returned by {@link useMcpConnections}. */
export interface UseMcpConnectionsResult {
  connections: McpConnection[];
  loading: boolean;
  error: boolean;
  /** The number of the current read; it goes up each time the list loads again. */
  request: number;
  /** The Mac could not read its hosted account, so `connections` can miss servers of the account. */
  hostedFailed: boolean;
  /** Replace one connection from a mutation answer, or drop it when `next` is null. */
  replace: (id: string, next: McpConnection | null) => void;
  refetch: () => void;
}

/**
 * Merge the Mac's own connections with the linked hosted account's.
 *
 * Remote servers live only on the hosted account, so the Mac and the web show
 * the same ones and no remote token is kept on the Mac. The Mac's own list
 * gives its dataset links, and its old remote rows marked `legacy`: the user
 * connects each one again on the hosted account. A hosted row with the same
 * name hides the old row, and a connected one makes it `stale`, to delete.
 *
 * Args:
 *     own: The Mac's own connections.
 *     hosted: The hosted account's connections, or null when the Mac is not linked.
 *
 * Returns:
 *     The rows to show, and the old rows that a hosted connection replaced.
 */
export function mergeMacConnections(
  own: McpConnection[],
  hosted: McpConnection[] | null,
): { rows: McpConnection[]; stale: McpConnection[] } {
  const remote = (hosted ?? []).filter((c) => c.server_url);
  const hostedByName = new Map(remote.map((c) => [c.name, c]));
  const rows: McpConnection[] = [];
  const stale: McpConnection[] = [];
  for (const c of own) {
    if (!c.server_url) {
      rows.push(c);
      continue;
    }
    const replacement = hostedByName.get(c.name);
    if (!replacement) rows.push({ ...c, legacy: true });
    else if (replacement.status === "connected") stale.push(c);
  }
  return { rows: [...rows, ...remote], stale };
}

/** Load the connections; on the Mac, merge its own list with the hosted one and drop replaced old rows. */
async function loadMcpConnections(): Promise<{ rows: McpConnection[]; hostedFailed: boolean }> {
  if (!isLocalMode())
    return { rows: (await listMcpConnections()).connections, hostedFailed: false };
  const linked = wasLinked();
  const [own, hosted] = await Promise.all([
    listMcpConnections("local"),
    // A failed hosted read must not hide the Mac's own rows; with no hosted list nothing is stale.
    linked ? listMcpConnections("hosted").catch(() => null) : Promise.resolve(null),
  ]);
  const { rows, stale } = mergeMacConnections(own.connections, hosted?.connections ?? null);
  // The hosted row serves the name now; a failed delete only leaves the hidden old row for the next load.
  for (const c of stale) void deleteMcpConnection(c.id, "local").catch(() => {});
  return { rows, hostedFailed: linked && !hosted };
}

/**
 * Fetch the caller's MCP server connections (`GET /mcp/connections`); the Mac
 * app also reads its linked hosted account (see {@link mergeMacConnections}). The
 * list loads again on {@link CONNECTORS_CHANGED_EVENT} and on a link change. A reload keeps the old
 * list while it runs and after it fails, so the rows do not flash.
 *
 * Args:
 *     enabled: When false the fetch is deferred — the import menu reads the
 *         list only once it opens.
 */
export function useMcpConnections(enabled = true): UseMcpConnectionsResult {
  const [connections, setConnections] = React.useState<McpConnection[]>([]);
  const [loading, setLoading] = React.useState(enabled);
  const [error, setError] = React.useState(false);
  const [hostedFailed, setHostedFailed] = React.useState(false);
  const [nonce, setNonce] = React.useState(0);

  const refetch = React.useCallback(() => setNonce((n) => n + 1), []);

  React.useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    setLoading(true);
    setError(false);
    loadMcpConnections()
      .then(({ rows, hostedFailed: failed }) => {
        if (cancelled) return;
        setConnections(rows);
        setHostedFailed(failed);
      })
      .catch(() => {
        if (!cancelled) setError(true);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [nonce, enabled]);

  React.useEffect(() => {
    if (!enabled) return;
    window.addEventListener(CONNECTORS_CHANGED_EVENT, refetch);
    const stopLink = isLocalMode() ? onLinkChange(refetch) : () => {};
    return () => {
      window.removeEventListener(CONNECTORS_CHANGED_EVENT, refetch);
      stopLink();
    };
  }, [enabled, refetch]);

  const replace = React.useCallback((id: string, next: McpConnection | null) => {
    setConnections((list) => {
      if (next === null) return list.filter((c) => c.id !== id);
      return list.some((c) => c.id === id)
        ? list.map((c) => (c.id === id ? next : c))
        : [...list, next];
    });
  }, []);

  return { connections, loading, error, request: nonce, hostedFailed, replace, refetch };
}
