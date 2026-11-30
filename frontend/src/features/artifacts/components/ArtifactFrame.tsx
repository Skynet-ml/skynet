"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { CircleNotch } from "@/shared/ui/icons";

import { frameDocument, isFrameLeft, isFrameReady, parseFrameError } from "../lib/frame-document";
import type { ArtifactKind } from "../lib/types";

function newToken(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : String(Math.random()).slice(2);
}

const READY_WAIT_MS = 2000;

/**
 * The preview frame. It has no `allow-same-origin`, so the artifact's code
 * runs in an opaque origin, away from the app's cookies, storage and DOM.
 * SVG gets no scripts at all.
 */
export function ArtifactFrame({
  kind,
  content,
  title,
  onError,
}: {
  kind: ArtifactKind;
  content: string;
  title: string;
  onError: (message: string) => void;
}) {
  const ref = React.useRef<HTMLIFrameElement | null>(null);
  // A new document gets a new token, so a late error from the old one does not attach to it.
  const token = React.useMemo(newToken, [kind, content]);
  const frame = React.useMemo(() => frameDocument(kind, content, token), [kind, content, token]);
  const [loadedDoc, setLoadedDoc] = React.useState<string | null>(null);
  // A frame that runs scripts shows only after its own document says it loaded. A move
  // before the first load sends no leave message and only one load, so that load alone
  // must not show the other page.
  const [readyDoc, setReadyDoc] = React.useState<string | null>(null);
  // The sandbox lets a frame move itself to another page, and the policy covers
  // only the first document. The document's leave message or a second load of
  // the same document is that move, so the frame goes. A reload would run the
  // move again, in a loop.
  const [movedDoc, setMovedDoc] = React.useState<string | null>(null);
  const onErrorRef = React.useRef(onError);
  React.useEffect(() => {
    onErrorRef.current = onError;
  }, [onError]);

  // A layout effect listens before the browser runs the frame's document, so its ready
  // message cannot come first.
  React.useLayoutEffect(() => {
    const listen = (event: MessageEvent) => {
      // Any frame can post here; only this frame's window with its token counts.
      if (event.source !== ref.current?.contentWindow) return;
      if (frame && isFrameReady(event.data, token)) return setReadyDoc(frame.doc);
      if (frame && isFrameLeft(event.data, token)) {
        setMovedDoc(frame.doc);
        return onErrorRef.current(msg("artifacts.frame_navigated"));
      }
      const error = parseFrameError(event.data, token);
      if (error !== null) onErrorRef.current(error || msg("artifacts.preview_error_unknown"));
    };
    window.addEventListener("message", listen);
    return () => window.removeEventListener("message", listen);
  }, [token, frame]);

  const doc = frame?.doc;
  const waits = !!frame?.scripts && loadedDoc === doc && readyDoc !== doc;
  React.useEffect(() => {
    if (!waits || !doc) return;
    // The ready message comes right after the load, so a load with none is another page.
    const timer = setTimeout(() => {
      setMovedDoc(doc);
      onErrorRef.current(msg("artifacts.frame_navigated"));
    }, READY_WAIT_MS);
    return () => clearTimeout(timer);
  }, [waits, doc]);

  if (!frame) return null;
  const shown = frame.scripts ? readyDoc === frame.doc : loadedDoc === frame.doc;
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
