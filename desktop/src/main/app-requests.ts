/**
 * The request filter of the app's own windows. A page of an agent or of an MCP app
 * shows there in a frame, and its policy names the hosts that it may use. A policy
 * reads names only: a public name can point at this computer. This filter looks at
 * the address, so such a name does not reach a server on this computer.
 *
 * It looks on every port: the T3 server picks its own port, and this process does
 * not know it. Those servers speak plain http, so an https request does not need a look.
 */
import type { Session } from "electron";
import { isLoopback } from "./agent-browser";

/**
 * Stop a request that reaches this computer through another name.
 *
 * Args:
 *   ses: The session of the app's windows. The app itself uses only the loopback names.
 */
export function refuseRenamedServers(ses: Pick<Session, "webRequest" | "resolveHost">): void {
  ses.webRequest.onBeforeRequest(({ url }, callback) => {
    const host = /^(http|ws):/i.test(url) ? new URL(url).hostname.replace(/^\[|\]$/g, "") : null;
    if (host === null || isLoopback(host)) return callback({ cancel: false });
    ses.resolveHost(host).then(
      ({ endpoints }) => callback({ cancel: endpoints.some((endpoint) => isLoopback(endpoint.address)) }),
      () => callback({ cancel: true }),
    );
  });
}
