"use client";

import * as React from "react";

import { listDatasets } from "@/shared/lib/api";
import { msg } from "@/shared/lib/messages";
import { CircleNotch } from "@/shared/ui/icons";

import { bindArtifactDataset, bridgeApi } from "../lib/api";
import { createBridgeHost } from "../lib/bridge-host";
import { ARTIFACT_QUESTION_EVENT, type ArtifactQuestion } from "../lib/bridge-protocol";
import { frameDocument, parseFrameError } from "../lib/frame-document";
import type { ArtifactKind } from "../lib/types";

function newToken(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : String(Math.random()).slice(2);
}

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
}: {
  kind: ArtifactKind;
  content: string;
  title: string;
  onError: (message: string) => void;
  /** The saved artifact; without it, every bridge call answers "unavailable". */
  artifactId?: string | null;
}) {
  const ref = React.useRef<HTMLIFrameElement | null>(null);
  // A new document gets a new token, so a late error from the old one does not attach to it.
  const token = React.useMemo(newToken, [kind, content]);
  const frame = React.useMemo(() => frameDocument(kind, content, token), [kind, content, token]);
  const [loadedDoc, setLoadedDoc] = React.useState<string | null>(null);
  // The sandbox lets a frame move itself to another page, and the policy covers
  // only the first document. A second load of the same document is that move,
  // so the frame goes. A reload would run the move again, in a loop.
  const [movedDoc, setMovedDoc] = React.useState<string | null>(null);
  const onErrorRef = React.useRef(onError);
  React.useEffect(() => {
    onErrorRef.current = onError;
  }, [onError]);

  React.useEffect(() => {
    // A new document gets a new host, so its rate limit starts again.
    const bridge = createBridgeHost({
      token,
      artifactId,
      frame: () => ref.current?.contentWindow,
      api: bridgeApi,
      onNoDataset: (id) => void askForDataset(id),
    });
    const listen = (event: MessageEvent) => {
      // Any frame can post here; only this frame's window with its token counts.
      if (event.source !== ref.current?.contentWindow) return;
      const error = parseFrameError(event.data, token);
      if (error) onErrorRef.current(error);
      else void bridge(event);
    };
    window.addEventListener("message", listen);
    return () => window.removeEventListener("message", listen);
  }, [token, artifactId]);

  if (!frame) return null;
  const onLoad = () => {
    if (loadedDoc !== frame.doc) return setLoadedDoc(frame.doc);
    setMovedDoc(frame.doc);
    onErrorRef.current(msg("artifacts.frame_navigated"));
  };
  if (movedDoc === frame.doc) return <div className="h-full min-h-0 w-full bg-white" />;
  return (
    <div className="relative h-full min-h-0 w-full bg-white">
      <iframe
        ref={ref}
        title={title}
        srcDoc={frame.doc}
        sandbox={frame.scripts ? "allow-scripts" : ""}
        referrerPolicy="no-referrer"
        className="absolute inset-0 size-full border-0"
        onLoad={onLoad}
      />
      {loadedDoc !== frame.doc && <FrameLoading label={msg("artifacts.loading")} />}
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
