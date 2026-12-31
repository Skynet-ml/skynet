/** The private line to the page of an MCP app. A page that the frame moves to never gets it. */

const DOCUMENT = "t3-mcp-app-document";
const HANDSHAKE_MS = 5000;
const MAX_UNCONFIRMED = 256;

export type AppLinkStop = "missing" | "navigated";

export interface AppLink {
  post: (message: unknown) => void;
  dispose: () => void;
}

/**
 * Listens to the frame. Attach it before the frame loads its document.
 *
 * The first script of the document sends one port and the proof. Each later message counts only
 * after that script answers a probe on the port, so a message of another page never counts.
 */
export function attachAppLink(
  frame: HTMLIFrameElement,
  proof: string,
  deliver: (data: unknown) => void,
  onStop: (reason: AppLinkStop) => void,
): AppLink {
  let port: MessagePort | null = null;
  let loads = 0;
  let nextProbe = 0;
  let disposed = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const unconfirmed = new Map<number, unknown>();

  const dispose = () => {
    if (disposed) return;
    disposed = true;
    clearTimeout(timer);
    window.removeEventListener("message", onMessage);
    frame.removeEventListener("load", onLoad);
    if (port) port.onmessage = null;
    port?.close();
    port = null;
    unconfirmed.clear();
  };
  const stop = (reason: AppLinkStop) => {
    if (disposed) return;
    dispose();
    onStop(reason);
  };

  function onMessage(event: MessageEvent) {
    if (disposed || event.source === null || event.source !== frame.contentWindow) return;
    if (!port) {
      const data = event.data as { t3?: unknown; proof?: unknown } | null;
      if (data?.t3 !== DOCUMENT || data.proof !== proof || event.ports.length !== 1) {
        for (const other of event.ports) other.close();
        stop("missing");
        return;
      }
      clearTimeout(timer);
      port = event.ports[0]!;
      port.onmessage = ({ data: answer }: MessageEvent) => {
        if (answer?.closed === true) return stop("navigated");
        const probe: unknown = answer?.alive;
        if (typeof probe !== "number" || !unconfirmed.has(probe)) return;
        const message = unconfirmed.get(probe);
        unconfirmed.delete(probe);
        deliver(message);
      };
      return;
    }
    if (unconfirmed.size >= MAX_UNCONFIRMED) return;
    unconfirmed.set(nextProbe, event.data);
    port.postMessage({ alive: nextProbe++ });
  }

  function onLoad() {
    loads += 1;
    if (loads > 1) stop(port ? "navigated" : "missing");
    else if (!port) timer = setTimeout(() => stop("missing"), HANDSHAKE_MS);
  }

  window.addEventListener("message", onMessage);
  frame.addEventListener("load", onLoad);
  return {
    post: (message) => port?.postMessage({ message, origin: window.location.origin }),
    dispose,
  };
}
