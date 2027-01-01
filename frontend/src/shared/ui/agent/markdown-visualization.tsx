"use client";

/**
 * Draws a ```visualize fence on the conversation's sandbox domain, as
 * ChatGPT draws its inline charts. The message renderer loads this module
 * only when a reply holds a closed visualize fence, so the chart library
 * stays out of every other chat.
 */

import * as React from "react";

import { useWait } from "@/shared/hooks/use-wait";
import { msg } from "@/shared/lib/messages";
import { ArrowClockwise, ArrowsOut, DownloadSimple, WarningCircle } from "@/shared/ui/icons";
import { CopyButton } from "@/shared/ui/copy-button";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogTitle } from "@/shared/ui/primitives/dialog";
import { fillWritten } from "./model-parts";
import { LoadingState } from "@/shared/ui/loading-state";
import { ChartSkeleton } from "@/shared/ui/rows-skeleton";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { UiActionsContext } from "./ui-block-view";
import {
  CHART_CSP,
  USERCONTENT_BRIDGE,
  USERCONTENT_CONNECT,
  hasUsercontentWebview,
  isUsercontentHello,
  readUsercontentMessage,
  usercontentUrl,
  type RunUserCode,
} from "./usercontent";
import {
  quotableError,
  visualizationDownload,
  visualizationStyle,
  type VisualizationTheme,
} from "./visualization-frame";
import { VISUALIZATION_RUNTIME } from "./visualization-runtime";

// The frame's room before it reports its own height.
const LOADING_HEIGHT = 240;

// A sandbox page that does not answer in this time is down or blocked.
const HANDSHAKE_MS = 15_000;

// The desktop app's chart partition. The main process accepts a webview only
// with this partition and a sandbox URL.
const USERCONTENT_PARTITION = "persist:skynet-usercontent";

function newId(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : String(Math.random()).slice(2);
}

// A view with no conversation id (a draft chat, the docs panel, a shared chat)
// uses this one domain for every chart it shows until the page loads again.
const PAGE_CONVERSATION = newId();

/** Call `onChange` when the app switches between light and dark. */
function subscribeTheme(onChange: () => void) {
  const observer = new MutationObserver(onChange);
  observer.observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
  return () => observer.disconnect();
}

function readDark() {
  return document.documentElement.classList.contains("dark");
}

const noSubscribe = () => () => {};

/**
 * Read the app's theme for the frame.
 *
 * Args:
 *   dark: Whether the app shows its dark theme.
 *
 * Returns:
 *   The theme, with the page's background and text colours.
 */
function readTheme(dark: boolean): VisualizationTheme {
  const style = getComputedStyle(document.documentElement);
  return {
    dark,
    background: style.getPropertyValue("--background").trim() || "Canvas",
    foreground: style.getPropertyValue("--foreground").trim() || "CanvasText",
  };
}

type FrameState =
  | { kind: "loading" }
  | { kind: "ready"; height: number }
  | { kind: "error"; message: string };

/** One frame that runs the fragment, with its loading and error states. */
function VisualizationFrame({ code, className }: { code: string; className?: string }) {
  const actions = React.useContext(UiActionsContext);
  const conversation = actions?.conversationId || PAGE_CONVERSATION;
  const dark = React.useSyncExternalStore(subscribeTheme, readDark, () => false);
  // The server and hydration have no theme to read, so the frame loads only in the browser.
  const client = React.useSyncExternalStore(
    noSubscribe,
    () => true,
    () => false,
  );
  const webview = client && hasUsercontentWebview(window);
  const [url, setUrl] = React.useState<{ conversation: string; url: string } | null>(null);
  React.useEffect(() => {
    let live = true;
    void usercontentUrl(conversation).then((u) => {
      if (live) setUrl({ conversation, url: u });
    });
    return () => {
      live = false;
    };
  }, [conversation]);
  const src = url?.conversation === conversation ? url.url : null;
  // A new run id (and a new frame) for each run: a reload or a theme change.
  const [run, setRun] = React.useState(newId);
  const [built, setBuilt] = React.useState({ code, dark });
  if (built.code !== code || built.dark !== dark) {
    setBuilt({ code, dark });
    setRun(newId());
  }
  const [state, setState] = React.useState<FrameState>({ kind: "loading" });
  const wait = useWait({
    key: "visualization",
    active: state.kind === "loading",
    subject: run,
    failed: state.kind === "error",
  });
  const [blocked, setBlocked] = React.useState<string[]>([]);
  const frame = React.useRef<HTMLElement>(null);

  React.useEffect(() => {
    if (!src) return;
    const origin = new URL(src).origin;
    // A theme change keeps the last height, so the chart does not jump to the loading box.
    setState((s) => (s.kind === "ready" ? s : { kind: "loading" }));
    setBlocked([]);
    let height = 0;
    let ready = false;
    const channel = new MessageChannel();
    channel.port1.onmessage = (event) => {
      const m = readUsercontentMessage(event.data, run);
      if (!m) return;
      if (m.type === "error") return setState({ kind: "error", message: m.message });
      if (m.type === "violation")
        return setBlocked((list) =>
          list.includes(m.origin) ? list : [...list, m.origin].slice(-3),
        );
      if (m.type === "height") height = m.height;
      if (m.type === "ready") ready = true;
      setState((s) => (s.kind === "error" ? s : { kind: "ready", height }));
    };
    const call: RunUserCode = {
      type: "runUserCode",
      id: run,
      code,
      libraries: VISUALIZATION_RUNTIME,
      style: visualizationStyle(readTheme(dark)),
      csp: CHART_CSP,
    };
    let sent = false;
    const send = (handOver: (port: MessagePort) => void) => {
      if (sent) return;
      sent = true;
      handOver(channel.port2);
      channel.port1.postMessage(call);
    };
    // The web app: the host page says hello from its own origin.
    const onMessage = (event: MessageEvent) => {
      const target = (frame.current as HTMLIFrameElement | null)?.contentWindow;
      if (!target || !isUsercontentHello(event, target, origin)) return;
      send((port) => target.postMessage({ type: USERCONTENT_CONNECT }, origin, [port]));
    };
    // The desktop app: the webview is a separate page, so the preload carries
    // the port to the main process, which hands it to that webview.
    const element = frame.current as (HTMLElement & { getWebContentsId?: () => number }) | null;
    const onDomReady = () => {
      const guestId = element?.getWebContentsId?.();
      if (typeof guestId !== "number") return;
      send((port) =>
        window.postMessage({ type: USERCONTENT_BRIDGE, guestId, origin }, window.location.origin, [
          port,
        ]),
      );
    };
    window.addEventListener("message", onMessage);
    element?.addEventListener("dom-ready", onDomReady);
    const timer = window.setTimeout(() => {
      if (!ready) setState((s) => (s.kind === "error" ? s : { kind: "error", message: "" }));
    }, HANDSHAKE_MS);
    return () => {
      window.removeEventListener("message", onMessage);
      element?.removeEventListener("dom-ready", onDomReady);
      window.clearTimeout(timer);
      channel.port1.close();
    };
    // code and dark change the run id, so the run id stands for them here.
  }, [src, run, webview]);

  if (state.kind === "error") {
    // The fragment writes the error text, so it goes in only as one short quoted line.
    const quoted = quotableError(state.message);
    const fixPrompt = quoted
      ? fillWritten({ error: quoted }, (values) => msg("shared.agent.visualization_fix_prompt", values))
      : msg("shared.agent.visualization_fix_prompt", { error: msg("shared.agent.visualization_error") });
    return (
      <div
        role="alert"
        className="flex flex-col items-start gap-2 rounded-lg border border-border-subtle p-4 text-sm"
      >
        <div className="flex items-center gap-2 text-muted-foreground">
          <WarningCircle className="size-4 shrink-0" aria-hidden="true" />
          {msg("shared.agent.visualization_error")}
        </div>
        <div className="flex gap-2">
          <Button
            variant="ghost"
            size="icon-sm"
            className="text-muted-foreground hover:text-foreground"
            aria-label={msg("shared.agent.visualization_reload")}
            onClick={() => {
              setState({ kind: "loading" });
              setRun(newId());
            }}
          >
            <ArrowClockwise className="size-3.5" aria-hidden="true" />
          </Button>
          <Button
            variant="outline"
            size="sm"
            disabled={!actions || actions.busy}
            onClick={() => actions?.send(fixPrompt)}
          >
            {msg("shared.agent.visualization_fix")}
          </Button>
        </div>
      </div>
    );
  }
  const ready = state.kind === "ready";
  const frameProps = {
    ref: frame,
    src,
    title: msg("shared.agent.visualization"),
    // A webview must stay a flex box: its inner frame fills it only then
    // (Electron docs). As a block, the inner frame keeps a small default
    // height, so the chart scrolls inside it and the rest of the box is empty.
    className: ready
      ? `${webview ? "flex" : "block"} w-full border-0`
      : `invisible absolute inset-x-0 top-0 w-full border-0${webview ? " flex" : ""}`,
    style: {
      height: ready ? state.height : LOADING_HEIGHT,
      colorScheme: dark ? "dark" : "light",
    },
  };
  return (
    <div className={className} style={ready ? undefined : { height: LOADING_HEIGHT }}>
      {!ready && (
        <div className="relative h-full">
          {/* A slow load shows the progress below, which hides this chart bone. */}
          <LoadingState
            wait={null}
            srLabel={msg("shared.agent.visualization_loading")}
            skeleton={<ChartSkeleton height={LOADING_HEIGHT} />}
          />
          <WaitProgress wait={wait} label={msg("shared.agent.visualization_loading")} floating />
        </div>
      )}
      {src !== null &&
        (webview ? (
          // The main process forces the webview's sandbox and preferences.
          React.createElement("webview", {
            ...frameProps,
            key: run,
            partition: USERCONTENT_PARTITION,
          })
        ) : (
          <iframe
            key={run}
            {...frameProps}
            ref={frame as React.RefObject<HTMLIFrameElement | null>}
            src={src}
            // The host page needs its own origin to frame the chart. The chart
            // itself runs in an inner frame with an opaque origin.
            sandbox="allow-scripts allow-same-origin"
            referrerPolicy="no-referrer"
          />
        ))}
      {blocked.length > 0 && (
        <p className="mt-1 text-xs text-muted-foreground">
          {blocked.map((origin) => (
            <span key={origin} className="me-2 inline-block">
              {msg("shared.agent.visualization_blocked", { origin })}
            </span>
          ))}
        </p>
      )}
    </div>
  );
}

/**
 * Save the visualization as a page that works offline.
 *
 * Args:
 *   code: The fragment.
 */
function download(code: string) {
  const page = visualizationDownload(code, VISUALIZATION_RUNTIME, readTheme(readDark()));
  const url = URL.createObjectURL(new Blob([page], { type: "text/html" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = "visualization.html";
  a.click();
  // Revoking at once can cancel the download in some browsers.
  window.setTimeout(() => URL.revokeObjectURL(url), 0);
}

export default function MarkdownVisualization({ code }: { code: string }) {
  const [expanded, setExpanded] = React.useState(false);
  return (
    <div className="md-visualization group/viz relative">
      <VisualizationFrame code={code} className="relative" />
      <div
        role="toolbar"
        aria-label={msg("shared.agent.visualization_actions")}
        className="absolute top-1 end-1 flex gap-0.5 rounded-md bg-background opacity-0 transition-opacity group-hover/viz:opacity-100 focus-within:opacity-100 any-pointer-coarse:opacity-100"
      >
        <CopyButton
          text={code}
          ariaLabel={msg("shared.agent.copy_code")}
          copiedAriaLabel={msg("shared.agent.copied")}
          copiedMs={2000}
        />
        <Button
          variant="ghost"
          size="icon-xs"
          aria-label={msg("shared.agent.visualization_download")}
          onClick={() => download(code)}
        >
          <DownloadSimple className="size-3.5" aria-hidden="true" />
        </Button>
        <Button
          variant="ghost"
          size="icon-xs"
          aria-label={msg("shared.agent.visualization_expand")}
          aria-haspopup="dialog"
          onClick={() => setExpanded(true)}
        >
          <ArrowsOut className="size-3.5" aria-hidden="true" />
        </Button>
      </div>
      <Dialog open={expanded} onOpenChange={setExpanded}>
        <DialogContent
          aria-describedby={undefined}
          className="flex max-h-[90vh] w-[90vw] max-w-[90vw] flex-col px-4 pt-12 pb-4 sm:max-w-[90vw]"
        >
          <DialogTitle className="sr-only">{msg("shared.agent.visualization")}</DialogTitle>
          {expanded && (
            <VisualizationFrame code={code} className="relative min-h-0 overflow-auto" />
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}
