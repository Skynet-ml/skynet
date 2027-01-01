/**
 * The request filter of the app's own windows. A page of an agent or of an MCP app
 * shows there in a frame, and its policy names the hosts that it may use. A policy
 * reads names only: a public name can point at this computer. This filter looks at
 * the address, so such a name does not reach the servers of Skynet.
 */
import type { Session } from "electron";
import { hostToResolve, isLoopback } from "./agent-browser";

/**
 * Stop a request that reaches the app's own servers through another name.
 *
 * Args:
 *   ses: The session of the app's windows.
 *   ownOrigins: The app's own addresses. The app itself uses only the loopback names.
 */
export function refuseRenamedServers(ses: Pick<Session, "webRequest" | "resolveHost">, ownOrigins: () => readonly string[]): void {
  ses.webRequest.onBeforeRequest(({ url }, callback) => {
    const host = /^(https?|wss?):/i.test(url) ? hostToResolve(url, ownOrigins()) : null;
    if (host === null || isLoopback(host)) return callback({ cancel: false });
    ses.resolveHost(host).then(
      ({ endpoints }) => callback({ cancel: endpoints.some((endpoint) => isLoopback(endpoint.address)) }),
      () => callback({ cancel: true }),
    );
  });
}
