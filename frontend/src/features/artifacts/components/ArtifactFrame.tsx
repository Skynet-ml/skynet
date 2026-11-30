"use client";

import * as React from "react";

import { apiUrl, listDatasets } from "@/shared/lib/api";
import { tI18n } from "@/shared/lib/i18n";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { CircleNotch } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";

import {
  ArtifactApiError,
  artifactRuntimeStatus,
  bindArtifactDataset,
  bridgeApi,
  grantArtifactConnector,
  openArtifactRuntime,
  setArtifactBudget,
} from "../lib/api";
import { askChatForGrant, createBridgeHost, type BridgeApi, type ConnectorGrantRequest } from "../lib/bridge-host";
import { ARTIFACT_QUESTION_EVENT, type ArtifactQuestion } from "../lib/bridge-protocol";
import { frameDocument, isFrameLeft, isFrameReady, parseFrameError } from "../lib/frame-document";
import type { ArtifactKind, ArtifactRuntimeState } from "../lib/types";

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
    // A new document gets a new host, so its rate limit starts again.
    const bridge = createBridgeHost({
      token,
      artifactId,
      frame: () => ref.current?.contentWindow,
      api,
      onNoDataset: (id) => void askForDataset(id),
      onGrant: askForConnector,
      leaves: () => counts.current.lefts,
    });
    const listen = (event: MessageEvent) => {
      // Any frame can post here; only this frame's window with its token counts.
      if (event.source !== ref.current?.contentWindow) return;
      if (isFrameReady(event.data, token)) return setReady(true);
      if (isFrameLeft(event.data, token)) {
        setReady(false);
        return setLefts(++counts.current.lefts);
      }
      const error = parseFrameError(event.data, token);
      if (error !== null) onErrorRef.current(error || msg("artifacts.preview_error_unknown"));
      else void bridge(event);
    };
    window.addEventListener("message", listen);
    return () => window.removeEventListener("message", listen);
  }, [token, artifactId, api]);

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

// The pane asks for the state of a build or a start this often.
const RUNTIME_POLL_MS = 2000;
// A shown server can stop (idle, cap, a newer version), so the pane checks it now and then.
const LIVE_POLL_MS = 30000;
// A raise of a spent cap adds the same amount as the default first cap.
const RAISE_CENTS = 500;

type AppView =
  | { kind: "wait"; label: MessageKey }
  | { kind: "frame"; src: string }
  | { kind: "error"; text: string; action: { label: string; run: () => Promise<unknown> } | null };

/**
 * The hex SHA-256 of a version's content, so the routes pick the version the pane shows.
 *
 * Args:
 *   content: The version's content.
 *
 * Returns:
 *   The digest as lowercase hex.
 */
async function sha256Hex(content: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(content));
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

function usd(cents: number): string {
  return new Intl.NumberFormat(getActiveIntlLocale(), {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: 2,
  }).format(cents / 100);
}

/**
 * The frame of an app artifact (SKY-1055). It builds the bundle or starts the
 * server of the version the pane shows, then loads the API's frame path. The
 * path never holds the sandbox address. The frame has no `allow-same-origin`,
 * and the frame route sends the same sandbox in its policy.
 */
export function AppFrame({
  artifactId,
  content,
  title,
  onError,
}: {
  artifactId: string | null;
  content: string;
  title: string;
  onError: (message: string) => void;
}) {
  const [view, setView] = React.useState<AppView>({
    kind: "wait",
    label: "artifacts.runtime.starting",
  });
  const [attempt, setAttempt] = React.useState(0);
  const onErrorRef = React.useRef(onError);
  React.useEffect(() => {
    onErrorRef.current = onError;
  }, [onError]);

  React.useEffect(() => {
    if (!artifactId) return;
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    // Two panes on two versions of one server would restart each other forever.
    let reopened = false;
    const again = (run: () => Promise<unknown>) => async () => {
      try {
        await run();
      } catch (error) {
        // A refused cap change shows its reason, not the same button again.
        return fail(error);
      }
      if (!live) return;
      setView({ kind: "wait", label: "artifacts.runtime.starting" });
      setAttempt((n) => n + 1);
    };
    const fail = (error: unknown) => {
      if (!live) return;
      const code = error instanceof ArtifactApiError ? error.code : undefined;
      const params = (error instanceof ArtifactApiError && error.params) || {};
      const retry = { label: msg("artifacts.retry"), run: again(async () => {}) };
      if (code === "artifacts.runtime.budget_needed") {
        const cents = Number(params.default_cap_cents) || RAISE_CENTS;
        const run = again(() => setArtifactBudget(artifactId, cents));
        return setView({
          kind: "error",
          text: tI18n(code),
          action: { label: msg("artifacts.budget.set", { amount: usd(cents) }), run },
        });
      }
      if (code === "artifacts.runtime.cap_reached") {
        const cap = Number(params.cap_cents) || 0;
        const cents = cap + RAISE_CENTS;
        const run = again(() => setArtifactBudget(artifactId, cents));
        const text = msg("artifacts.budget.reached.text", {
          spent: usd(Number(params.spent_cents) || 0),
          cap: usd(cap),
        });
        return setView({
          kind: "error",
          text,
          action: { label: msg("artifacts.budget.raise", { amount: usd(cents) }), run },
        });
      }
      const text = code ? tI18n(code, params) : msg("artifacts.load_failed");
      setView({ kind: "error", text, action: retry });
      // The agent can fix a manifest; the pane's "send to agent" takes the reason to it.
      if (code === "artifacts.runtime.invalid_manifest") onErrorRef.current(text);
    };
    const show = (sha: string, fromStatus: boolean) => (state: ArtifactRuntimeState) => {
      if (!live) return;
      if (state.frame_path) {
        // Each answer holds a new ticket; a new src would reload the app, so the first one stays.
        const src = apiUrl(state.frame_path);
        setView((old) => (old.kind === "frame" ? old : { kind: "frame", src }));
        // An empty message clears an earlier failure notice of this version.
        onErrorRef.current("");
        if (state.mode === "server") watch(sha);
        return;
      }
      if (state.state === "starting" || state.state === "building") {
        setView({
          kind: "wait",
          label:
            state.state === "building"
              ? "artifacts.runtime.building"
              : "artifacts.runtime.starting",
        });
        timer = setTimeout(
          () => void artifactRuntimeStatus(artifactId, sha).then(show(sha, true), fail),
          RUNTIME_POLL_MS,
        );
        return;
      }
      // A server that stopped while the pane waited starts again; open never answers "stopped".
      if (state.state === "stopped" && fromStatus && !reopened) {
        reopened = true;
        return void openArtifactRuntime(artifactId, sha).then(show(sha, false), fail);
      }
      // A status row has no budget numbers; open answers the same refusal with them and the raise button.
      const budget =
        state.error_code === "artifacts.runtime.cap_reached" ||
        state.error_code === "artifacts.runtime.budget_needed";
      if (budget && fromStatus) {
        return void openArtifactRuntime(artifactId, sha).then(show(sha, false), fail);
      }
      const text = tI18n(state.error_code ?? "artifacts.runtime.unavailable");
      setView({
        kind: "error",
        text,
        action: { label: msg("artifacts.retry"), run: again(async () => {}) },
      });
      // Only a failed build or start is the app's fault, so only those go to the agent.
      if (
        state.error_code === "artifacts.runtime.build_failed" ||
        state.error_code === "artifacts.runtime.image_build_failed" ||
        state.error_code === "artifacts.runtime.start_failed"
      ) {
        onErrorRef.current(state.log_tail ? `${text}\n\n${state.log_tail}` : text);
      }
    };
    // The check of a shown server has its own handler: an idle stop must not open a new paid box by itself.
    const watch = (sha: string) => {
      const check = () =>
        void artifactRuntimeStatus(artifactId, sha).then(
          (state) => {
            if (!live) return;
            if (state.frame_path) return watch(sha);
            if (state.state === "stopped" && !state.error_code) {
              return setView({
                kind: "error",
                text: msg("artifacts.runtime.idle_stopped"),
                action: { label: msg("artifacts.runtime.open_again"), run: again(async () => {}) },
              });
            }
            show(sha, true)(state);
          },
          // A failed check keeps the working frame and checks again later.
          () => {
            if (live) watch(sha);
          },
        );
      timer = setTimeout(check, LIVE_POLL_MS);
    };
    void sha256Hex(content)
      .then((sha) => openArtifactRuntime(artifactId, sha).then(show(sha, false)))
      .catch(fail);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [artifactId, content, attempt]);

  if (!artifactId) {
    return (
      <div className="relative h-full min-h-0 w-full">
        <FrameLoading label={msg("artifacts.writing")} />
      </div>
    );
  }
  if (view.kind === "frame") {
    return (
      <div className="relative h-full min-h-0 w-full bg-white">
        <iframe
          title={title}
          src={view.src}
          sandbox="allow-scripts allow-forms"
          referrerPolicy="no-referrer"
          className="absolute inset-0 size-full border-0"
        />
      </div>
    );
  }
  if (view.kind === "wait") {
    return (
      <div className="relative h-full min-h-0 w-full">
        <FrameLoading label={msg(view.label)} />
      </div>
    );
  }
  return (
    <div
      role="alert"
      className="flex h-full min-h-0 flex-col items-center justify-center gap-3 p-4 text-center"
    >
      <p className="max-w-md text-sm text-muted-foreground" dir="auto">
        {view.text}
      </p>
      {view.action && (
        <Button variant="outline" size="sm" onClick={() => void view.action?.run().catch(() => {})}>
          {view.action.label}
        </Button>
      )}
    </div>
  );
}
