"use client";

import * as React from "react";

import { listDatasets } from "@/shared/lib/api";
import { msg } from "@/shared/lib/messages";
import { CircleNotch } from "@/shared/ui/icons";

import { bindArtifactDataset, bridgeApi, grantArtifactConnector } from "../lib/api";
import {
  askChatForGrant,
  askChatForJobStart,
  createBridgeHost,
  type BridgeApi,
  type ConnectorGrantRequest,
  type JobStartRequest,
} from "../lib/bridge-host";
import { ARTIFACT_QUESTION_EVENT, type ArtifactQuestion } from "../lib/bridge-protocol";
import { frameDocument, isFrameLeft, isFrameReady, parseFrameError } from "../lib/frame-document";
import type { ArtifactKind } from "../lib/types";

function newToken(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : String(Math.random()).slice(2);
}

// The ready message comes right after the document's load, so a load with none is another page.
const READY_WAIT_MS = 2000;
// A document that reloads itself says it loaded again; a page that never ends its load does not.
const LEAVE_WAIT_MS = 5000;

/**
 * Ask in the chat which of the user's own datasets the artifact uses.
 *
 * Args:
 *   artifactId: The artifact that has no dataset.
 */
async function askForDataset(artifactId: string): Promise<void> {
  const library = await listDatasets().catch(() => null);
  // Only the dataset's owner may write to it, so only owned datasets are choices.
  const own = (library?.datasets ?? []).filter((dataset) => dataset.role === "owner");
  const question: ArtifactQuestion = {
    id: `dataset:${artifactId}`,
    artifactId,
    title: msg("artifacts.question.dataset.title"),
    text: msg(own.length ? "artifacts.question.dataset.text" : "artifacts.question.dataset.empty"),
    choices: own.map((dataset) => ({ id: dataset.id, label: dataset.name })),
    choose: async (choiceId) => {
      if (!choiceId) return true;
      return bindArtifactDataset(artifactId, choiceId).then(
        () => true,
        () => false,
      );
    },
  };
  window.dispatchEvent(new CustomEvent(ARTIFACT_QUESTION_EVENT, { detail: question }));
}

/**
 * Ask in the chat whether the artifact may use one of the user's connectors (SKY-1052).
 *
 * Args:
 *   request: The artifact, the connector and the tool the call runs.
 *
 * Returns:
 *   True once the allow is kept; false for a deny, a dismiss, or no answer in time.
 */
function askForConnector(request: ConnectorGrantRequest): Promise<boolean> {
  return askChatForGrant(request, {
    grant: grantArtifactConnector,
    text: msg,
  });
}

/**
 * Ask in the chat whether the artifact may start one background job (SKY-1053).
 *
 * Args:
 *   request: The artifact and the job it asks to start.
 *
 * Returns:
 *   True for an allow; false for a deny, a dismiss, or no answer in time.
 */
function askForJobStart(request: JobStartRequest): Promise<boolean> {
  return askChatForJobStart(request, { text: msg });
}

/**
 * The preview frame. It has no `allow-same-origin`, so the artifact's code
 * runs in an opaque origin, away from the app's cookies, storage and DOM.
 * SVG gets no scripts at all. The frame's `window.skynet` calls reach the
 * bridge routes through this host, and only for a saved artifact.
 */
export function ArtifactFrame({
  kind,
  content,
  title,
  onError,
  artifactId = null,
  api = bridgeApi,
}: {
  kind: ArtifactKind;
  content: string;
  title: string;
  onError: (message: string) => void;
  /** The saved artifact; without it, every bridge call answers "unavailable". */
  artifactId?: string | null;
  /** The routes the bridge calls; a host whose data is not an artifact row (SKY-1056) gives its own. */
  api?: BridgeApi;
}) {
  // A new document gets a new token, so a late error from the old one does not attach to it.
  const token = React.useMemo(newToken, [kind, content]);
  const frame = React.useMemo(() => frameDocument(kind, content, token), [kind, content, token]);
  if (!frame) return null;
  // A new document gets a new iframe, so its sandbox and its counts start fresh.
  return (
    <LiveFrame
      key={token}
      doc={frame.doc}
      scripts={frame.scripts}
      token={token}
      title={title}
      onError={onError}
      artifactId={artifactId}
      api={api}
    />
  );
}

/** One document's frame: it shows the document only while the document is its own. */
function LiveFrame({
  doc,
  scripts,
  token,
  title,
  onError,
  artifactId,
  api,
}: {
  doc: string;
  scripts: boolean;
  token: string;
  title: string;
  onError: (message: string) => void;
  artifactId: string | null;
  api: BridgeApi;
}) {
  const ref = React.useRef<HTMLIFrameElement | null>(null);
  // The sandbox lets a frame move itself to another page, and the policy covers only
  // the first document. So a frame that runs scripts shows only while its own document
  // says it loaded. Each document of this frame posts one leave message before the next
  // load, so a load with more loads than leaves before it comes after the hook was
  // removed, and the frame goes. A move with no ready message in time removes it too. A
  // reload would run the move again, in a loop.
  const [loads, setLoads] = React.useState(0);
  const [lefts, setLefts] = React.useState(0);
  // The leave message and the next load can both come before React renders, so the
  // load compares counts that do not wait for a render.
  const counts = React.useRef({ loads: 0, lefts: 0 });
  const [ready, setReady] = React.useState(false);
  const [moved, setMoved] = React.useState(false);
  const onErrorRef = React.useRef(onError);
  React.useEffect(() => {
    onErrorRef.current = onError;
  }, [onError]);
  const live = React.useRef(true);
  React.useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);
  const move = React.useCallback(() => {
    if (!live.current) return;
    setMoved(true);
    onErrorRef.current(msg("artifacts.frame_navigated"));
  }, []);

  // A layout effect listens before the browser runs the frame's document, so its ready
  // message cannot come first.
  React.useLayoutEffect(() => {
    // A moved frame keeps no host: a document.open() can clear the page's leave listener,
    // so only the move closes an open job question, and a late allow starts no job.
    if (moved) return;
    // A new document gets a new host, so its rate limit starts again.
    const gone = new AbortController();
    let page = new AbortController();
    const bridge = createBridgeHost({
      token,
      artifactId,
      frame: () => ref.current?.contentWindow,
      api,
      onNoDataset: (id) => void askForDataset(id),
      onGrant: askForConnector,
      // Routes of another host (SKY-1056) have no artifact row to run a job on; it asks nothing.
      onJobStart: api === bridgeApi ? askForJobStart : undefined,
      signal: gone.signal,
      pageSignal: () => page.signal,
      leaves: () => counts.current.lefts,
    });
    const listen = (event: MessageEvent) => {
      // Any frame can post here; only this frame's window with its token counts.
      if (event.source !== ref.current?.contentWindow) return;
      if (isFrameReady(event.data, token)) return setReady(true);
      if (isFrameLeft(event.data, token)) {
        page.abort();
        page = new AbortController();
        setReady(false);
        return setLefts(++counts.current.lefts);
      }
      const error = parseFrameError(event.data, token);
      if (error !== null) onErrorRef.current(error || msg("artifacts.preview_error_unknown"));
      else void bridge(event);
    };
    window.addEventListener("message", listen);
    return () => {
      window.removeEventListener("message", listen);
      gone.abort();
    };
  }, [token, artifactId, api, moved]);

  const waits = scripts && !ready && (loads > lefts || lefts > 0);
  const wait = loads > lefts ? READY_WAIT_MS : LEAVE_WAIT_MS;
  React.useEffect(() => {
    if (!waits) return;
    const timer = setTimeout(move, wait);
    return () => clearTimeout(timer);
  }, [waits, wait, loads, move]);

  const shown = scripts ? ready : loads > 0;
  // The load and the leave message come from different task sources, so the browser can
  // run the load first. The check waits one task for a leave message on its way.
  const onLoad = () =>
    setTimeout(() => {
      const now = counts.current;
      if (scripts ? now.loads > now.lefts : now.loads > 0) return move();
      if (live.current) setLoads(++now.loads);
    }, 0);
  if (moved) return <div className="h-full min-h-0 w-full bg-white" />;
  return (
    <div className="relative h-full min-h-0 w-full bg-white">
      <iframe
        ref={ref}
        title={title}
        srcDoc={doc}
        sandbox={scripts ? "allow-scripts" : ""}
        referrerPolicy="no-referrer"
        className="absolute inset-0 size-full border-0"
        // A page under the cover gets no clicks or keys.
        inert={!shown}
        onLoad={onLoad}
      />
      {!shown && <FrameLoading label={msg("artifacts.loading")} />}
    </div>
  );
}

/** A loading cover the size of the preview, so the layout does not move. */
export function FrameLoading({ label }: { label: string }) {
  return (
    <div
      role="status"
      className="absolute inset-0 flex items-center justify-center gap-2 bg-background text-sm text-muted-foreground"
    >
      <CircleNotch className="size-4 animate-spin" aria-hidden />
      {label}
    </div>
  );
}
