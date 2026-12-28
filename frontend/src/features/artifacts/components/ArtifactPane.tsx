"use client";

import * as React from "react";

import { useWait } from "@/shared/hooks/use-wait";
import { artifactEdits, type EditsInRows } from "@/shared/lib/list-edits";
import { formatMsg, msg } from "@/shared/lib/messages";
import { useAfterPaint } from "@/shared/lib/use-after-paint";
import { cn } from "@/shared/lib/utils";
import type { EdgeCaseNode } from "@/shared/types/hardening";
import { fillWritten, type Message } from "@/shared/ui/agent/model-parts";
import { Warning } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";

import { artifactWriteStart, type PaneTab } from "../hooks/use-artifacts";
import {
  ArtifactApiError,
  deleteArtifact,
  getArtifact,
  getArtifactSetup,
  getArtifactVersion,
  renameArtifact,
} from "../lib/api";
import type { BridgeApi } from "../lib/bridge-host";
import type { Artifact, ArtifactSetup } from "../lib/types";
import { ArtifactHeader, type ArtifactView } from "./ArtifactHeader";
import { ArtifactFrame, FrameLoading } from "./ArtifactFrame";
import { artifactInfo, renameTitle, saveForShare, useArtifactActions } from "./ArtifactActions";
import { ArtifactCode, ArtifactPreview } from "./renderers";
import { SetupStage } from "./SetupStage";
import { VersionSwitcher } from "./VersionSwitcher";

/**
 * The header's info icon and its Rename, Share and Delete actions: the same set
 * as the artifact's row in the library list. Share saves the artifact to the
 * library first, because the shared object is the library entry.
 */
function HeaderActions({ artifact, onChange }: { artifact: Artifact; onChange: () => void }) {
  const actions = useArtifactActions({
    title: artifact.title || msg("artifacts.untitled"),
    info: artifactInfo({
      updatedAt: artifact.updated_at,
      chat: artifact.conversation_id ? undefined : null,
    }),
    rename: async (title) => {
      await renameTitle(artifact.id, title, renameArtifact);
      onChange();
    },
    share: () => saveForShare(artifact.id),
    remove: async () => {
      await deleteArtifact(artifact.id);
      onChange();
    },
    deleteDescription: msg("artifacts.delete_description"),
  });
  return (
    <>
      {actions.buttons}
      {actions.dialogs}
    </>
  );
}

type Load =
  | { status: "loading" }
  | { status: "ready"; artifact: Artifact; setup: ArtifactSetup | null }
  | { status: "error" }
  | { status: "deleted" };

/**
 * Read an artifact, with its newest version, each time its tab asks.
 *
 * Args:
 *   id: The artifact, or null for a new one the agent still writes.
 *   reload: Bumps when the artifact changed.
 *   saved: The `reload` of the last save. An answer from before it is an older
 *     version, so it does not stay on screen.
 *
 * Returns:
 *   The load state, a retry, and whether the state answers the newest read.
 */
function useArtifact(
  id: string | null,
  reload: number,
  saved: number,
): [Load, () => void, boolean] {
  const [attempt, setAttempt] = React.useState(0);
  const [load, setLoad] = React.useState<{
    id: string;
    key: string;
    reload: number;
    load: Load;
    /** The renames that the read artifact already holds. */
    edits: EditsInRows;
  } | null>(null);
  artifactEdits.useEdits();
  const key = `${id}:${reload}:${attempt}`;
  React.useEffect(() => {
    if (!id) return;
    let live = true;
    const edits = artifactEdits.savedNow();
    // A failed setup read is a failed load, so a shared UI never renders before its setup (SKY-1057).
    Promise.all([getArtifact(id), getArtifactSetup(id)]).then(
      ([artifact, setup]) => {
        const stage = setup?.state ? setup : null;
        if (live)
          setLoad({ id, key, reload, edits, load: { status: "ready", artifact, setup: stage } });
      },
      (error: unknown) => {
        if (!live) return;
        const gone = error instanceof ArtifactApiError && error.status === 404;
        setLoad({ id, key, reload, edits, load: { status: gone ? "deleted" : "error" } });
      },
    );
    return () => {
      live = false;
    };
  }, [id, key, reload]);
  const retry = React.useCallback(() => setAttempt((n) => n + 1), []);
  // A reload keeps the last answer on screen until the new one comes, so the pane does not blink.
  const current =
    load &&
    (load.key === key || (load.id === id && load.reload >= saved && load.load.status === "ready"));
  let shown: Load = current ? load.load : { status: "loading" };
  if (load && shown.status === "ready") {
    const [artifact] = artifactEdits.show([shown.artifact], load.edits, (row) => row.id);
    shown = { ...shown, artifact: artifact! };
  }
  return [shown, retry, load?.key === key];
}

/**
 * Read one old version of an artifact when the pane shows it.
 *
 * Args:
 *   id: The artifact.
 *   number: A version before the latest, or null when the pane shows the latest.
 *   reload: Bumps when the tab opens again, so a failed read runs again.
 *   onMissing: Called on a 404; every number up to the latest exists, so the artifact is probably deleted.
 *
 * Returns:
 *   The version's `content`: undefined before the answer, null when the artifact
 *   has no such version. `failed` tells that the read failed, and `retry` reads again.
 */
function useOldVersion(
  id: string | null,
  number: number | null,
  reload: number,
  onMissing: () => void,
): { content: string | null | undefined; failed: boolean; retry: () => void } {
  // Only the latest version can change, so an old one is read once.
  const [read, setRead] = React.useState<Readonly<Record<string, string | null>>>({});
  const [failed, setFailed] = React.useState<string | null>(null);
  const [attempt, setAttempt] = React.useState(0);
  const key = `${id}:${number}`;
  const content = read[key];
  const known = content !== undefined;
  React.useEffect(() => {
    if (!id || number === null || known) return;
    let live = true;
    // A late answer goes under its own key, so it never shows as another version.
    const keep = (text: string | null) => setRead((all) => ({ ...all, [key]: text }));
    getArtifactVersion(id, number).then(
      (version) => keep(version.content),
      (error: unknown) => {
        if (!live) return;
        if (error instanceof ArtifactApiError && error.status === 404) {
          keep(null);
          onMissing();
        } else setFailed(key);
      },
    );
    return () => {
      live = false;
      setFailed(null);
    };
  }, [attempt, id, key, known, number, onMissing, reload]);
  const retry = React.useCallback(() => setAttempt((n) => n + 1), []);
  return { content, failed: failed === key, retry };
}

function Notice({ children, action }: { children: React.ReactNode; action?: React.ReactNode }) {
  return (
    <div className="flex shrink-0 items-center gap-2 border-b border-border/60 bg-muted/40 px-3 py-2 text-xs text-foreground">
      <span className="min-w-0 flex-1">{children}</span>
      {action}
    </div>
  );
}

/**
 * One of the two stacked views. The change is a fade only, and `visibility`
 * hides the covered one: `display: none` would resize a running page to zero.
 */
function Layer({
  on,
  className,
  children,
}: {
  on: boolean;
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <div
      inert={!on}
      className={cn(
        "absolute inset-0 transition-[opacity,visibility] duration-150 ease-out",
        !on && "invisible",
        className,
      )}
    >
      {children}
    </div>
  );
}

/**
 * One artifact's view: the header, the error notice, and
 * the Preview or Code body. While the agent writes, Code shows the text so
 * far and Preview shows a loading cover of the same size.
 */
export function ArtifactPane({
  tab,
  onVersion,
  onTitle,
  onSendError,
  onBack,
  onShowChat,
}: {
  tab: PaneTab;
  onVersion: (version: number | null) => void;
  /** The loaded artifact's title, so the tab and the dialog name it. */
  onTitle?: (title: string) => void;
  /** Send a preview error to the agent; absent when the host has no chat. */
  onSendError?: (prompt: Message) => void;
  onBack?: () => void;
  /** Bring the chat on screen, then call `show`, when given, to scroll to the version's card. */
  onShowChat?: (show?: () => void) => void;
}) {
  const [load, retry, fresh] = useArtifact(tab.id, tab.reload, tab.saved);
  const [view, setView] = React.useState<ArtifactView>("preview");
  const [error, setError] = React.useState<{ content: string; message: string } | null>(null);
  // The content whose other view stays mounted under this one, so going back is instant.
  // Only a view the user opened is kept: a preview never runs before its first look.
  const [kept, setKept] = React.useState<string | null>(null);

  const artifact = load.status === "ready" ? load.artifact : null;
  const setup = load.status === "ready" ? load.setup : null;
  const latest = artifact?.latest_version ?? 0;
  // Only a loaded artifact knows its latest version, so no old version shows while it loads or fails.
  const asked =
    !tab.writing && artifact && tab.version !== null && tab.version < latest ? tab.version : null;
  const version = useOldVersion(tab.id, asked, tab.reload, retry);
  // A missing version waits for the artifact's own read, which tells a deleted artifact.
  // An artifact that still exists shows its latest.
  const old = version.content === null && fresh ? null : asked;
  const saved = old === null ? (artifact?.content ?? null) : (version.content ?? null);
  // An edit by replacement sends no full text, so its draft keeps the saved text.
  const content = tab.writing ? (tab.draft ?? saved) : saved;
  const kind = artifact?.kind ?? tab.kind;
  const title = artifact?.title || tab.title;
  const writing = useWait({
    key: "artifact-write",
    active: tab.writing,
    startedAt: artifactWriteStart(tab.callId),
    // A failed edit goes back to the saved version with a reload, but only a save sets `saved`.
    failed: tab.failed || tab.saved !== tab.reload,
  });
  const reading = useWait({
    key: "artifact-read",
    active:
      !tab.writing &&
      !tab.failed &&
      content === null &&
      !version.failed &&
      (load.status === "loading" || load.status === "ready"),
    subject: `${tab.id}:${tab.version}`,
    failed: tab.writing || content === null,
    typicalMs: 2000,
  });
  const onTitleRef = React.useRef(onTitle);
  React.useEffect(() => {
    onTitleRef.current = onTitle;
  }, [onTitle]);
  const loadedTitle = artifact?.title;
  React.useEffect(() => {
    if (loadedTitle) onTitleRef.current?.(loadedTitle);
  }, [loadedTitle]);
  // Another version leaves no kept view: both would draw again, one of them out of sight.
  if (kept !== null && kept !== content) setKept(null);
  // The header follows a version click at once; the body comes one paint later,
  // because a page runs its script on the app's own thread.
  const drawn = useAfterPaint(content);
  // After a wait for content, `drawn` can still hold the version before it for one paint.
  const [covered, setCovered] = React.useState(content === null);
  if (covered ? content !== null && drawn === content : content === null) setCovered(!covered);
  const shownError = error && error.content === content ? error.message : null;
  const reportError = React.useCallback(
    (message: string) => {
      if (drawn !== null) setError({ content: drawn, message });
    },
    [drawn],
  );

  const pending = setup?.state === "pending";
  let body: React.ReactNode = null;
  let preview: React.ReactNode = null;
  let code: React.ReactNode = null;
  if (tab.writing) {
    if (view === "code" && content !== null) {
      code = <ArtifactCode content={content} kind={kind ?? "code"} title={title} />;
    } else {
      body = <FrameLoading label={msg("artifacts.writing")} wait={writing} />;
    }
  } else if (tab.failed) {
    body = (
      <p className="flex items-center gap-2 p-4 text-sm text-muted-foreground">
        <Warning className="size-4 shrink-0 text-destructive" aria-hidden />
        {msg("artifacts.card_failed")}
      </p>
    );
  } else if (load.status === "deleted") {
    body = <p className="p-4 text-sm text-muted-foreground">{msg("artifacts.deleted")}</p>;
  } else if (load.status === "error" || version.failed) {
    body = (
      <div className="flex flex-col items-start gap-2 p-4 text-sm text-muted-foreground">
        <p>{msg("artifacts.load_failed")}</p>
        <Button variant="outline" size="xs" onClick={version.failed ? version.retry : retry}>
          {msg("artifacts.retry")}
        </Button>
      </div>
    );
  } else if (content === null || drawn === null || covered || !kind) {
    body = <FrameLoading wait={reading} />;
  } else {
    const both = kept === drawn;
    if (view === "code" || both) code = <ArtifactCode content={drawn} kind={kind} title={title} />;
    if (pending) {
      // The code view stays open, so the receiver can read the code before it runs.
      if (view === "preview") preview = <SetupStage setup={setup} onConfirmed={retry} />;
    } else if (view === "preview" || both) {
      preview = (
        <ArtifactPreview
          content={drawn}
          kind={kind}
          title={title}
          onError={reportError}
          artifactId={tab.id}
        />
      );
    }
  }

  return (
    <div className="flex h-full min-h-0 flex-col bg-background">
      <ArtifactHeader
        title={title}
        kind={kind}
        content={content}
        view={view}
        onView={(next) => {
          if (next === view) return;
          if (next === "code" && shownError) {
            // A preview that failed mounts again on return, and reports its own errors again.
            setError(null);
            setKept(null);
          } else {
            setKept(pending || tab.writing ? null : content);
          }
          setView(next);
        }}
        onBack={onBack}
        actions={
          // A shared UI waiting for its setup stage is not the receiver's yet, so it has no Share.
          artifact && !tab.writing && !pending ? (
            <HeaderActions artifact={artifact} onChange={retry} />
          ) : null
        }
        versions={
          artifact && latest > 0 && !tab.writing ? (
            <VersionSwitcher
              artifactId={artifact.id}
              shown={old ?? latest}
              latest={latest}
              onPick={onVersion}
            />
          ) : null
        }
      />
      {shownError && (
        <Notice
          action={
            onSendError && (
              <Button
                variant="outline"
                size="xs"
                onClick={() => {
                  onSendError(
                    fillWritten({ title, error: shownError }, (values) =>
                      formatMsg("artifacts.fix_prompt", values),
                    ),
                  );
                  // The sent message shows in the chat, so the send brings the chat on screen as "Show in chat" does.
                  onShowChat?.();
                }}
              >
                {msg("artifacts.send_error")}
              </Button>
            )
          }
        >
          <span className="flex items-start gap-1.5">
            <Warning className="mt-0.5 size-3.5 shrink-0 text-destructive" aria-hidden />
            <span className="min-w-0">
              {msg("artifacts.preview_error")}{" "}
              <bdi dir="ltr" className="break-words font-mono">
                {shownError}
              </bdi>
            </span>
          </span>
        </Notice>
      )}
      <div className="relative min-h-0 flex-1">
        {body}
        {preview && <Layer on={view === "preview"}>{preview}</Layer>}
        {code && (
          <Layer
            on={view === "code"}
            className={cn("bg-background", view === "code" ? "starting:opacity-0" : "opacity-0")}
          >
            {code}
          </Layer>
        )}
      </div>
    </div>
  );
}

const HARDENING_COLUMNS = ["type", "node"];

function refuse(): Promise<never> {
  return Promise.reject({ status: 403 });
}

/**
 * Make the bridge routes of one hardening edge-case view (SKY-1056).
 *
 * The view reads its edge case from the hardening session, one row for each
 * catalog node. Every other method answers "forbidden": a verdict or a fix
 * decision changes the metric, so only Skynet's own bar outside the frame
 * sends it, and the bridge has no method for it.
 *
 * Args:
 *   nodes: The edge case's catalog nodes, or null when the session gave none.
 *
 * Returns:
 *   The bridge routes for the view's frame.
 */
export function hardeningBridgeApi(nodes: readonly EdgeCaseNode[] | null): BridgeApi {
  const all = nodes ?? [];
  return {
    dataRead: async (_id, { limit = 100, offset = 0 }) => ({
      columns: HARDENING_COLUMNS,
      rows: all.slice(offset, offset + limit).map((node, i) => ({
        id: offset + i,
        rev: "0",
        values: { type: node.type, node },
      })),
      total: all.length,
      offset,
      limit,
    }),
    writeColumns: refuse,
    storageGet: refuse,
    storageSet: refuse,
    modelCall: refuse,
    modelEstimate: refuse,
    connectorCall: refuse,
    jobStart: refuse,
    jobStop: refuse,
    jobList: refuse,
  };
}

/**
 * One hardening edge case as an artifact view (SKY-1056): the agent's html
 * page in the sandboxed frame. With no page, or when the page reports an
 * error, it shows `fallback`, the catalog renderer, so the user can still
 * give a verdict. The page has no share control and no version switcher.
 *
 * Args:
 *   exploitId: The claim the view shows.
 *   content: The agent's html page, or null when the generation failed.
 *   nodes: The claim's catalog nodes, which the page reads through `data.read`.
 *   title: The frame's accessible name.
 *   fallback: The catalog renderer of the same claim.
 */
export function HardeningViewFrame({
  exploitId,
  content,
  nodes,
  title,
  fallback,
}: {
  exploitId: string;
  content: string | null;
  nodes: readonly EdgeCaseNode[] | null;
  title: string;
  fallback: React.ReactNode;
}) {
  // Each poll brings new node objects; the same tree keeps its routes, so the frame's host stays.
  const tree = JSON.stringify(nodes ?? null);
  const api = React.useMemo(
    () => hardeningBridgeApi(JSON.parse(tree) as EdgeCaseNode[] | null),
    [tree],
  );
  const [failed, setFailed] = React.useState<string | null>(null);
  const onError = React.useCallback(() => setFailed(content), [content]);
  if (!content || failed === content) return <>{fallback}</>;
  return (
    <div className="relative h-[28rem] overflow-hidden rounded-lg border border-border/60">
      <ArtifactFrame
        kind="html"
        content={content}
        title={title}
        onError={onError}
        artifactId={`hardening:${exploitId}`}
        api={api}
      />
    </div>
  );
}
