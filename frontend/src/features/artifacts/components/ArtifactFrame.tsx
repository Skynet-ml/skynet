"use client";

import * as React from "react";

import { useWait, type Wait } from "@/shared/hooks/use-wait";
import { apiUrl, listDatasetEntries } from "@/shared/lib/api";
import { tI18n } from "@/shared/lib/i18n";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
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
import {
  askChatForGrant,
  askChatForJobStart,
  createBridgeHost,
  type BridgeApi,
  type ConnectorGrantRequest,
  type JobStartRequest,
} from "../lib/bridge-host";
import { ARTIFACT_QUESTION_EVENT, type ArtifactQuestion } from "../lib/bridge-protocol";
import {
  appDocument,
  frameDocument,
  isFrameLeft,
  isFrameReady,
  parseFrameError,
  REMOTE_SANDBOX,
} from "../lib/frame-document";
import type { ArtifactKind, ArtifactRuntimeState } from "../lib/types";
import { LoadingState } from "@/shared/ui/loading-state";
import { WaitProgress } from "@/shared/ui/wait-progress";

function newToken(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : String(Math.random()).slice(2);
}

// The ready message comes right after the document's load, so a load with none is another page.
const READY_WAIT_MS = 2000;
// A document that reloads itself says it loaded again; a page that never ends its load does not.
const LEAVE_WAIT_MS = 5000;
// A new version stays behind the old one until its page is ready, for at most this long.
const SWAP_WAIT_MS = 600;
// A little longer than the fade, so the old frame goes only when the new one covers it.
const SWAP_FADE_MS = 200;
// The cover holds this long over a loaded page, for the first paint. Matches its delay class.
const COVER_HOLD_MS = 100;

const ignoreError = () => {};

/**
 * Ask in the chat which of the user's own datasets the artifact uses.
 *
 * Args:
 *   artifactId: The artifact that has no dataset.
 */
async function askForDataset(artifactId: string): Promise<void> {
  const library = await listDatasetEntries().catch(() => null);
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
  onFrameMessage,
  remote = false,
}: {
  kind: ArtifactKind;
  content: string;
  title: string;
  onError: (message: string) => void;
  /** The saved artifact; without it, every bridge call answers "unavailable". */
  artifactId?: string | null;
  /** The routes the bridge calls; a host whose data is not an artifact row (SKY-1056) gives its own. */
  api?: BridgeApi;
  /** Gets each message of the shown page that is not the frame's own. The page is untrusted. */
  onFrameMessage?: (data: unknown) => void;
  /** Lets an html page use any web address, send forms, save files and open windows. */
  remote?: boolean;
}) {
  // A new document gets a new token, so a late error from the old one does not attach to it.
  const token = React.useMemo(newToken, [kind, content]);
  const frame = React.useMemo(() => frameDocument(kind, content, token, remote), [kind, content, token, remote]);
  // The last frame that was on screen. It stays under a new version until that one is ready,
  // so a version change shows no loading cover. Another artifact's frame never stays.
  const [last, setLast] = React.useState<{
    token: string;
    frame: NonNullable<typeof frame>;
    artifactId: string | null;
    api: BridgeApi;
  } | null>(null);
  if (!frame) return null;
  const under =
    last && last.token !== token && last.artifactId === artifactId && last.api === api
      ? last
      : null;
  // A new document gets a new iframe, so its sandbox and its counts start fresh.
  // The old frame comes first in the list: a frame that moves in the DOM loads again.
  return (
    <div className="relative h-full min-h-0 w-full">
      {[...(under ? [under] : []), { token, frame, artifactId, api }].map((item) => (
        <LiveFrame
          key={item.token}
          doc={item.frame.doc}
          scripts={item.frame.scripts}
          remote={remote}
          token={item.token}
          title={title}
          onError={item === under ? ignoreError : onError}
          onFrameMessage={item === under ? undefined : onFrameMessage}
          artifactId={artifactId}
          api={api}
          covered={item === under}
          over={under !== null && item !== under}
          onSettled={item === under ? undefined : () => setLast(item)}
        />
      ))}
    </div>
  );
}

/** One document's frame: it shows the document only while the document is its own. */
function LiveFrame({
  doc,
  scripts,
  remote = false,
  token,
  title,
  onError,
  artifactId,
  api,
  covered = false,
  over = false,
  onSettled,
  onFrameMessage,
}: {
  doc: string;
  scripts: boolean;
  remote?: boolean;
  token: string;
  title: string;
  onError: (message: string) => void;
  artifactId: string | null;
  api: BridgeApi;
  /** An old version that a new one replaces: it shows but takes no clicks or keys. */
  covered?: boolean;
  /** This frame replaces an old version, so it fades in once it has something to show. */
  over?: boolean;
  /** Called once this frame fully shows. */
  onSettled?: () => void;
  onFrameMessage?: (data: unknown) => void;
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
  const onFrameMessageRef = React.useRef(onFrameMessage);
  React.useLayoutEffect(() => {
    onFrameMessageRef.current = onFrameMessage;
  }, [onFrameMessage]);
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
      else {
        onFrameMessageRef.current?.(event.data);
        void bridge(event);
      }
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
  const [late, setLate] = React.useState(false);
  React.useEffect(() => {
    if (!over) return;
    const timer = setTimeout(() => setLate(true), SWAP_WAIT_MS);
    return () => clearTimeout(timer);
  }, [over]);
  const visible = !over || shown || moved || late;
  const settled = over ? visible : shown;
  const onSettledRef = React.useRef(onSettled);
  React.useEffect(() => {
    onSettledRef.current = onSettled;
  });
  React.useEffect(() => {
    if (!settled) return;
    const timer = setTimeout(() => onSettledRef.current?.(), SWAP_FADE_MS);
    return () => clearTimeout(timer);
  }, [settled]);
  // The page first paints a moment after it loads, and until then its frame is white.
  // So the cover stays over that first paint and fades out, and a dark page never flashes.
  const [uncovered, setUncovered] = React.useState(false);
  React.useEffect(() => {
    if (!shown) return setUncovered(false);
    const timer = setTimeout(() => setUncovered(true), COVER_HOLD_MS + SWAP_FADE_MS);
    return () => clearTimeout(timer);
  }, [shown]);
  if (moved) return <div className="absolute inset-0 bg-white" />;
  return (
    <div
      className={cn(
        "absolute inset-0 bg-white transition-opacity duration-150 ease-out",
        !visible && "opacity-0",
      )}
    >
      <iframe
        ref={ref}
        title={title}
        srcDoc={doc}
        sandbox={!scripts ? "" : remote ? REMOTE_SANDBOX : "allow-scripts"}
        referrerPolicy="no-referrer"
        className="absolute inset-0 size-full border-0"
        // A page under the cover gets no clicks or keys.
        inert={!shown || covered}
        onLoad={onLoad}
      />
      {!uncovered && (!over || late) && <FrameLoading name="artifact-frame" leaving={shown} />}
    </div>
  );
}

/** A loading cover the size of the preview, so the layout does not move. */
export function FrameLoading({
  label,
  wait,
  name,
  leaving = false,
}: {
  /** What takes the time, such as a build. A plain load shows no caption. */
  label?: string;
  /** The page is ready under the cover, so the cover fades out. */
  leaving?: boolean;
} & (
  | {
      /** The progress of a long wait. It takes the caption's place, with the same words. */
      wait: Wait | null;
      name?: undefined;
    }
  | {
      wait?: undefined;
      /** What loads, for a cover whose caller follows no wait. */
      name: string;
    }
)) {
  const srLabel = label ?? msg("artifacts.loading");
  return (
    <div
      className={cn(
        "absolute inset-0 bg-background",
        leaving &&
          "pointer-events-none opacity-0 transition-opacity delay-100 duration-200 ease-out",
      )}
    >
      {!leaving && (
        <div className="flex h-full flex-col items-center justify-center gap-4 px-4">
          {name !== undefined ? (
            <LoadingState name={name} label={label} srLabel={srLabel} className="py-0" />
          ) : (
            <>
              <LoadingState wait={wait} srLabel={srLabel} className="py-0" />
              <WaitProgress wait={wait} label={srLabel} />
            </>
          )}
        </div>
      )}
    </div>
  );
}

// The pane asks for the state of a build this often.
const RUNTIME_POLL_MS = 2000;
// A raise of a spent cap adds the same amount as the default first cap.
const RAISE_CENTS = 500;

type AppView =
  | { kind: "wait"; label: MessageKey; build?: { content: string; startedAt: number } }
  | { kind: "frame"; doc: string; token: string }
  | { kind: "error"; text: string; action: { label: string; run: () => Promise<unknown> } | null };

// When this page first saw each running build. It outlives the pane, so a pane that comes back
// in the middle of a build shows the whole time.
const buildStarts = new Map<string, number>();
const BUILD_FORGET_MS = 2 * 60 * 60_000;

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
 * The frame of an app artifact (SKY-1055). It builds the static bundle of the
 * version the pane shows, then shows the bundle's `index.html` in the same
 * sandboxed frame as an html artifact. No server runs: the page loads its
 * other files from the API's frame route, and its data calls go through the
 * bridge. The frame has no `allow-same-origin`.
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
    label: "artifacts.loading",
  });
  const [attempt, setAttempt] = React.useState(0);
  // The build of another version still shows until the new version's first answer.
  const build = view.kind === "wait" && view.build?.content === content ? view.build : null;
  // This pane joined a build that another pane saw start, and may have missed its end.
  const [joined, setJoined] = React.useState(false);
  const wait = useWait({
    key: "artifact-build",
    active: build !== null,
    startedAt: build?.startedAt,
    // Only a page on screen ends a build; an error or a new open says nothing about its time.
    failed: view.kind !== "frame" || joined,
  });
  // The time before the first answer, which is a page or the start of a build.
  const opening = useWait({
    key: "artifact-open",
    active: artifactId !== null && view.kind === "wait" && build === null,
    failed: view.kind === "error",
  });
  const onErrorRef = React.useRef(onError);
  React.useEffect(() => {
    onErrorRef.current = onError;
  }, [onError]);

  React.useEffect(() => {
    if (!artifactId) return;
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    // A build that a stopped process left behind shows "stopped" once it is stale; one new open builds again.
    let reopened = false;
    const again = (run: () => Promise<unknown>) => async () => {
      try {
        await run();
      } catch (error) {
        // A refused cap change shows its reason, not the same button again.
        return fail(error);
      }
      if (!live) return;
      setView({ kind: "wait", label: "artifacts.loading" });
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
      const key = `${artifactId}:${sha}`;
      if (state.state !== "building") buildStarts.delete(key);
      if (!live) return;
      if (state.frame_path && state.entry_html !== null) {
        // The page's relative URLs resolve against the bundle's frame route.
        const base = new URL(apiUrl(state.frame_path), window.location.href).href;
        const token = newToken();
        setView({ kind: "frame", doc: appDocument(state.entry_html, base, token), token });
        // An empty message clears an earlier failure notice of this version.
        onErrorRef.current("");
        return;
      }
      if (state.state === "building") {
        if (!fromStatus) {
          // By default the server ends a build before this limit, so an older start is of an earlier build.
          if (Date.now() - (buildStarts.get(key) ?? 0) > BUILD_FORGET_MS) buildStarts.delete(key);
          setJoined(buildStarts.has(key));
        }
        const startedAt = buildStarts.get(key) ?? Date.now();
        buildStarts.set(key, startedAt);
        setView({
          kind: "wait",
          label: "artifacts.runtime.building",
          build: { content, startedAt },
        });
        timer = setTimeout(
          () => void artifactRuntimeStatus(artifactId, sha).then(show(sha, true), fail),
          RUNTIME_POLL_MS,
        );
        return;
      }
      // Open never answers "stopped"; a status answers it for a build that went stale.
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
      // Only a failed build is the app's fault, so only that goes to the agent.
      if (
        state.error_code === "artifacts.runtime.build_failed" ||
        state.error_code === "artifacts.runtime.image_build_failed"
      ) {
        onErrorRef.current(state.log_tail ? `${text}\n\n${state.log_tail}` : text);
      }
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
        <FrameLoading name="artifact-write-app" label={msg("artifacts.writing")} />
      </div>
    );
  }
  if (view.kind === "frame") {
    return (
      <div className="relative h-full min-h-0 w-full">
        <LiveFrame
          key={view.token}
          doc={view.doc}
          scripts
          token={view.token}
          title={title}
          onError={onError}
          artifactId={artifactId}
          api={bridgeApi}
        />
      </div>
    );
  }
  if (view.kind === "wait") {
    return (
      <div className="relative h-full min-h-0 w-full">
        <FrameLoading label={msg(view.label)} wait={build ? wait : opening} />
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
