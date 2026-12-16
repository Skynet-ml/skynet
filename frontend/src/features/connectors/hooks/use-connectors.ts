"use client";

import * as React from "react";
import {
  getConnectors,
  listMcpConnections,
  type ConnectorProvider,
  type ConnectorStatus,
  type McpConnection,
} from "@/shared/lib/api";

/** Fired when a connector changes (Connectors tab or wizard host link), so every open list reads it again. */
export const CONNECTORS_CHANGED_EVENT = "skynet:connectors-changed";

/** Loading/error/data shape returned by {@link useConnectors}. */
export interface UseConnectorsResult {
  connectors: ConnectorStatus[];
  /** The Hugging Face entry, or null before the first load. */
  huggingFace: ConnectorStatus | null;
  /** Look up one provider's entry, or null before the first load. */
  byProvider: (provider: ConnectorProvider) => ConnectorStatus | null;
  loading: boolean;
  error: boolean;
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

  return { connectors, huggingFace, byProvider, loading, error, setConnectors, refetch };
}

/** Loading/error/data shape returned by {@link useMcpConnections}. */
export interface UseMcpConnectionsResult {
  connections: McpConnection[];
  loading: boolean;
  error: boolean;
  /** Replace one connection from a mutation answer, or drop it when `next` is null. */
  replace: (id: string, next: McpConnection | null) => void;
  refetch: () => void;
}

/**
 * Fetch the caller's MCP server connections (`GET /mcp/connections`). The
 * list loads again on {@link CONNECTORS_CHANGED_EVENT}. A reload keeps the old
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
  const [nonce, setNonce] = React.useState(0);

  const refetch = React.useCallback(() => setNonce((n) => n + 1), []);

  React.useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    setLoading(true);
    setError(false);
    listMcpConnections()
      .then((res) => {
        if (!cancelled) setConnections(res.connections);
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

  const replace = React.useCallback((id: string, next: McpConnection | null) => {
    setConnections((list) => {
      if (next === null) return list.filter((c) => c.id !== id);
      return list.some((c) => c.id === id)
        ? list.map((c) => (c.id === id ? next : c))
        : [...list, next];
    });
  }, []);

  return { connections, loading, error, replace, refetch };
}
