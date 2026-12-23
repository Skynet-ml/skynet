"use client";

import * as React from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import type { EdgeCaseNode } from "@/shared/types/hardening";
import { fillWritten, type Message } from "@/shared/ui/agent/model-parts";
import { Warning } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";

import type { PaneTab } from "../hooks/use-artifacts";
import {
  ArtifactApiError,
  deleteArtifact,
  getArtifact,
  getArtifactSetup,
  listArtifactVersions,
  renameArtifact,
} from "../lib/api";
import type { BridgeApi } from "../lib/bridge-host";
import type { Artifact, ArtifactSetup, ArtifactVersion } from "../lib/types";
import { ArtifactHeader, type ArtifactView } from "./ArtifactHeader";
import { ArtifactFrame, FrameLoading } from "./ArtifactFrame";
import { artifactInfo, saveForShare, useArtifactActions } from "./ArtifactActions";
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
      await renameArtifact(artifact.id, title);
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
  | { status: "ready"; artifact: Artifact; versions: readonly ArtifactVersion[]; setup: ArtifactSetup | null }
  | { status: "error" }
  | { status: "deleted" };

/**
 * Read an artifact and its versions each time its tab asks.
 *
 * Args:
 *   id: The artifact, or null for a new one the agent still writes.
 *   reload: Bumps when the artifact changed.
 *   saved: The `reload` of the last save. An answer from before it is an older
 *     version, so it does not stay on screen.
 *
 * Returns:
 *   The load state and a retry.
 */
function useArtifact(id: string | null, reload: number, saved: number): [Load, () => void] {
  const [attempt, setAttempt] = React.useState(0);
  const [load, setLoad] = React.useState<{ id: string; key: string; reload: number; load: Load } | null>(null);
  const key = `${id}:${reload}:${attempt}`;
  React.useEffect(() => {
    if (!id) return;
    let live = true;
    // A failed versions read is a failed load: an old version needs the list to show.
    // A failed setup read is one too, so a shared UI never renders before its setup (SKY-1057).
    Promise.all([getArtifact(id), listArtifactVersions(id), getArtifactSetup(id)]).then(
      ([artifact, versions, setup]) => {
        const stage = setup?.state ? setup : null;
        if (live) setLoad({ id, key, reload, load: { status: "ready", artifact, versions, setup: stage } });
      },
      (error: unknown) => {
        if (!live) return;
        const gone = error instanceof ArtifactApiError && error.status === 404;
        setLoad({ id, key, reload, load: { status: gone ? "deleted" : "error" } });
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
  return [current ? load.load : { status: "loading" }, retry];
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
 * One artifact's view: the header, the old-version and error notices, and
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
  const [load, retry] = useArtifact(tab.id, tab.reload, tab.saved);
  const [view, setView] = React.useState<ArtifactView>("preview");
  const [error, setError] = React.useState<{ content: string; message: string } | null>(null);

  const artifact = load.status === "ready" ? load.artifact : null;
  const versions = load.status === "ready" ? load.versions : [];
  const setup = load.status === "ready" ? load.setup : null;
  const latest = artifact?.latest_version ?? 0;
  // Only a loaded artifact knows its latest version, so no notice shows while it loads or fails.
  // A version that the list does not have shows the latest.
  const picked =
    !tab.writing && artifact && tab.version !== null && tab.version < latest
      ? versions.find((v) => v.number === tab.version)
      : undefined;
  const old = picked ? picked.number : null;
  const saved = picked ? picked.content : (artifact?.content ?? null);
  // An edit by replacement sends no full text, so its draft keeps the saved text.
  const content = tab.writing ? (tab.draft ?? saved) : saved;
  const kind = artifact?.kind ?? tab.kind;
  const title = artifact?.title || tab.title;
  const onTitleRef = React.useRef(onTitle);
  React.useEffect(() => {
    onTitleRef.current = onTitle;
  }, [onTitle]);
  const loadedTitle = artifact?.title;
  React.useEffect(() => {
    if (loadedTitle) onTitleRef.current?.(loadedTitle);
  }, [loadedTitle]);
  const shownError = error && error.content === content ? error.message : null;
  const reportError = React.useCallback(
    (message: string) => {
      if (content !== null) setError({ content, message });
    },
    [content],
  );

  let body: React.ReactNode;
  if (tab.writing) {
    body =
      view === "code" && content !== null ? (
        <ArtifactCode content={content} kind={kind ?? "code"} title={title} />
      ) : (
        <FrameLoading label={msg("artifacts.writing")} />
      );
  } else if (tab.failed) {
    body = (
      <p className="flex items-center gap-2 p-4 text-sm text-muted-foreground">
        <Warning className="size-4 shrink-0 text-destructive" aria-hidden />
        {msg("artifacts.card_failed")}
      </p>
    );
  } else if (load.status === "deleted") {
    body = <p className="p-4 text-sm text-muted-foreground">{msg("artifacts.deleted")}</p>;
  } else if (load.status === "error") {
    body = (
      <div className="flex flex-col items-start gap-2 p-4 text-sm text-muted-foreground">
        <p>{msg("artifacts.load_failed")}</p>
        <Button variant="outline" size="xs" onClick={retry}>
          {msg("artifacts.retry")}
        </Button>
      </div>
    );
  } else if (content === null || !kind) {
    body = <FrameLoading label={msg("artifacts.loading")} />;
  } else if (view === "code") {
    body = <ArtifactCode content={content} kind={kind} title={title} />;
  } else if (setup?.state === "pending") {
    // The code view stays open, so the receiver can read the code before it runs.
    body = <SetupStage setup={setup} onConfirmed={retry} />;
  } else {
    body = (
      <ArtifactPreview content={content} kind={kind} title={title} onError={reportError} artifactId={tab.id} />
    );
  }

  return (
    <div className="flex h-full min-h-0 flex-col bg-background">
      <ArtifactHeader
        title={title}
        kind={kind}
        content={content}
        view={view}
        onView={(next) => {
          // A preview that mounts again reports its own errors again.
          if (next !== view) setError(null);
          setView(next);
        }}
        onBack={onBack}
        actions={
          // A shared UI waiting for its setup stage is not the receiver's yet, so it has no Share.
          artifact && !tab.writing && setup?.state !== "pending" ? (
            <HeaderActions artifact={artifact} onChange={retry} />
          ) : null
        }
        versions={
          artifact && versions.length > 0 && !tab.writing ? (
            <VersionSwitcher
              artifactId={artifact.id}
              versions={versions}
              shown={old ?? latest}
              latest={latest}
              onPick={onVersion}
            />
          ) : null
        }
      />
      {old !== null && (
        <Notice
          action={
            <Button variant="outline" size="xs" onClick={() => onVersion(null)}>
              {msg("artifacts.show_latest")}
            </Button>
          }
        >
          {formatMsg("artifacts.old_version", { n: old, latest })}
        </Notice>
      )}
      {shownError && (
        <Notice
          action={
            onSendError && (
              <Button
                variant="outline"
                size="xs"
                onClick={() => {
                  onSendError(
                    fillWritten({ title, error: shownError }, (values) => formatMsg("artifacts.fix_prompt", values)),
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
      <div className="relative min-h-0 flex-1">{body}</div>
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
  const api = React.useMemo(() => hardeningBridgeApi(JSON.parse(tree) as EdgeCaseNode[] | null), [tree]);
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
