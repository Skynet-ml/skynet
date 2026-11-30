"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { CircleNotch } from "@/shared/ui/icons";

import { frameDocument, isFrameLeft, parseFrameError } from "../lib/frame-document";
import type { ArtifactKind } from "../lib/types";

function newToken(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : String(Math.random()).slice(2);
}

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
  // The sandbox lets a frame move itself to another page, and the policy covers
  // only the first document. The document's leave message or a second load of
  // the same document is that move, so the frame goes. A reload would run the
  // move again, in a loop.
  const [movedDoc, setMovedDoc] = React.useState<string | null>(null);
  const onErrorRef = React.useRef(onError);
  React.useEffect(() => {
    onErrorRef.current = onError;
  }, [onError]);

  React.useEffect(() => {
    const listen = (event: MessageEvent) => {
      // Any frame can post here; only this frame's window with its token counts.
      if (event.source !== ref.current?.contentWindow) return;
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
