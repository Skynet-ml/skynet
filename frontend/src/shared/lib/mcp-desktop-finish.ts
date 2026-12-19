/**
 * The Mac app's MCP sign-in finish. It runs for the whole window, so a sign-in
 * finishes also when the user closes Settings while the browser is open. It is
 * the only place that finishes a Mac sign-in; the connectors list only shows
 * the result.
 */

import { finishMcpConnection, type McpConnection } from "@/shared/lib/api";

/** A connector sign-in result from the Mac deep link (`desktop/src/preload`). */
export interface McpDesktopCallback {
  status: "authorized" | "failed";
  connection: string | null;
  handle: string | null;
  error: string | null;
}

/** The shape of the Mac preload bridge for connector sign-ins. */
export interface DesktopConnectorsBridge {
  onConnectorsChanged?: (listener: (change: McpDesktopCallback) => void) => () => void;
}

/** The outcome of one Mac sign-in, for the connectors list. */
export type McpDesktopResult =
  | { ok: true; connection: McpConnection }
  | { ok: false; connection: string | null; error: string | null; cause?: unknown };

/**
 * A message for the connectors list: the finish of a sign-in started (the
 * list stops its "not finished" timer), or its result.
 */
export type McpDesktopMessage = { finishing: string } | McpDesktopResult;

type Listener = (message: McpDesktopMessage) => void;

const listeners = new Set<Listener>();
// A failure that arrived while no list was open. The list shows it when it opens.
let unseenFailure: McpDesktopResult | null = null;

/** Return the Mac preload bridge, or null in a browser. */
export function desktopConnectorsBridge(): DesktopConnectorsBridge | null {
  if (typeof window === "undefined") return null;
  return (window as unknown as { skynetDesktop?: DesktopConnectorsBridge }).skynetDesktop ?? null;
}

/**
 * Listen for Mac sign-in messages.
 *
 * Args:
 *   listener: Called with each message.
 *
 * Returns:
 *   A function that stops the listener.
 */
export function onMcpDesktopResult(listener: Listener): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** Return the failure that no list saw yet, and forget it. */
export function takeUnseenMcpDesktopFailure(): McpDesktopResult | null {
  const failure = unseenFailure;
  unseenFailure = null;
  return failure;
}

function publish(message: McpDesktopMessage): void {
  if ("ok" in message && !message.ok && listeners.size === 0) unseenFailure = message;
  for (const listener of listeners) listener(message);
}

/**
 * Finish each Mac sign-in that the bridge reports.
 *
 * Args:
 *   bridge: The Mac preload bridge.
 *   onFailure: Called after a failed sign-in, so the user can see the error.
 *   finish: The finish request. Tests replace it. A remote sign-in on the
 *     Mac runs on the linked hosted account, so the finish goes there too.
 *
 * Returns:
 *   A function that stops the subscription.
 */
export function startMcpDesktopFinish(
  bridge: DesktopConnectorsBridge,
  onFailure: () => void,
  finish: (id: string, handle: string) => Promise<McpConnection> = (id, handle) =>
    finishMcpConnection(id, handle, "hosted"),
): () => void {
  const unsubscribe = bridge.onConnectorsChanged?.((change) => {
    void (async () => {
      if (change.status === "authorized" && change.connection && change.handle) {
        // Tell the list the finish runs, so it shows the pending row until the answer comes.
        publish({ finishing: change.connection });
        try {
          publish({ ok: true, connection: await finish(change.connection, change.handle) });
          return;
        } catch (cause) {
          const code = (cause as { code?: unknown } | null)?.code;
          publish({
            ok: false,
            connection: change.connection,
            error: typeof code === "string" ? code : null,
            cause,
          });
        }
      } else {
        publish({
          ok: false,
          connection: change.connection,
          error: change.error ?? "mcp_connection.declined",
        });
      }
      onFailure();
    })();
  });
  return unsubscribe ?? (() => {});
}
