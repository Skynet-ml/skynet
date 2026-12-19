"use client";

/**
 * Draws a ```visualize fence in a sandboxed frame, as ChatGPT draws its
 * inline charts. The message renderer loads this module only when a reply
 * holds a closed visualize fence, so the chart library stays out of every
 * other chat.
 */

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { ArrowClockwise, ArrowsOut, DownloadSimple, WarningCircle } from "@/shared/ui/icons";
import { CopyButton } from "@/shared/ui/copy-button";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogTitle } from "@/shared/ui/primitives/dialog";
import { UiActionsContext } from "./ui-block-view";
import {
  quotableError,
  readVisualizationMessage,
  visualizationDocument,
  type VisualizationTheme,
} from "./visualization-frame";
import { VISUALIZATION_RUNTIME } from "./visualization-runtime";

// The frame's room before it reports its own height.
const LOADING_HEIGHT = 240;

function newToken(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : String(Math.random()).slice(2);
}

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

/** One frame that runs the fragment, with its loading and error states. */
function VisualizationFrame({ code, className }: { code: string; className?: string }) {
  const actions = React.useContext(UiActionsContext);
  const dark = React.useSyncExternalStore(subscribeTheme, readDark, () => false);
  // The server and hydration have no theme to read, so the frame loads only in the browser.
  const client = React.useSyncExternalStore(
    noSubscribe,
    () => true,
    () => false,
  );
  // A new token for each document (a reload, a theme change), so a message
  // from an earlier document does not count.
  const [token, setToken] = React.useState(newToken);
  const [built, setBuilt] = React.useState({ code, dark });
  if (built.code !== code || built.dark !== dark) {
    setBuilt({ code, dark });
    setToken(newToken());
  }
  const [state, setState] = React.useState<
    { kind: "loading" } | { kind: "ready"; height: number } | { kind: "error"; message: string }
  >({ kind: "loading" });
  const height = React.useRef(0);
  const frame = React.useRef<HTMLIFrameElement>(null);
  // The token of the document that posted "ready". Loads before that are its
  // own (and Firefox's about:blank); a load after it is a navigation.
  const readyToken = React.useRef<string | null>(null);
  const doc = React.useMemo(
    () =>
      client ? visualizationDocument(code, VISUALIZATION_RUNTIME, readTheme(dark), token) : null,
    [client, code, dark, token],
  );
  React.useEffect(() => {
    // A theme change keeps the last height, so the chart does not jump to the loading box.
    setState((s) => (s.kind === "ready" ? s : { kind: "loading" }));
    const onMessage = (event: MessageEvent) => {
      const m = readVisualizationMessage(event, frame.current?.contentWindow, token);
      if (!m) return;
      if (m.kind === "error") return setState({ kind: "error", message: m.message });
      if (m.kind === "height") height.current = m.height;
      if (m.kind === "ready") readyToken.current = token;
      setState((s) => (s.kind === "error" ? s : { kind: "ready", height: height.current }));
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [doc, token]);

  // The navigation guard should cancel every navigation. If one gets through,
  // remove the frame, so the page it went to does not stay in the chat.
  const onLoad = () => {
    if (readyToken.current === token) setState({ kind: "error", message: "" });
  };

  if (state.kind === "error") {
    // The fragment writes the error text, so it goes in only as one short quoted line.
    const fixPrompt = msg("shared.agent.visualization_fix_prompt", {
      error: quotableError(state.message) || msg("shared.agent.visualization_error"),
    });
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
          <Button variant="outline" size="sm" onClick={() => setToken(newToken())}>
            <ArrowClockwise className="size-3.5" aria-hidden="true" />
            {msg("shared.agent.visualization_reload")}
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
  return (
    <div className={className} style={ready ? undefined : { height: LOADING_HEIGHT }}>
      {!ready && (
        <div role="status" className="grid h-full place-items-center text-sm text-muted-foreground">
          {msg("shared.agent.visualization_loading")}
        </div>
      )}
      {doc !== null && (
        <iframe
          ref={frame}
          // No allow-same-origin: the fragment runs in an opaque origin, away from the app.
          sandbox="allow-scripts"
          srcDoc={doc}
          onLoad={onLoad}
          title={msg("shared.agent.visualization")}
          className={
            ready ? "block w-full border-0" : "invisible absolute inset-x-0 top-0 w-full border-0"
          }
          style={{
            height: ready ? state.height : LOADING_HEIGHT,
            colorScheme: dark ? "dark" : "light",
          }}
        />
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
  const page = visualizationDocument(code, VISUALIZATION_RUNTIME, readTheme(readDark()), null);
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
