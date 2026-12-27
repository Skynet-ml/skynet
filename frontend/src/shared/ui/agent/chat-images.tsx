"use client";

import * as React from "react";

import {
  ChatImage,
  FailedTile,
  type MediaAttachment,
  MediaTiles,
  MediaViewer,
  useResolvedMedia,
} from "./media-attachments";

/** Where the making of an image stands. */
export interface ImageCreation {
  state: "creating" | "done" | "failed" | "cancelled";
  /** What the state says: the wait's name, or why there is no image. */
  label: string;
}

/**
 * The images of one tool call. A made image, or a single one, shows large; more images from
 * another tool are a row of tiles. An image that cannot show says why.
 *
 * Args:
 *   images: The stored images; one with a `problem` has no file.
 *   creation: Set when the tool makes images.
 *   caption: A quiet line below, such as the prompt that made the image.
 */
export function ChatImages({
  images,
  creation,
  caption,
}: {
  images: readonly MediaAttachment[];
  creation?: ImageCreation;
  caption?: string;
}) {
  const stored = React.useMemo(() => images.filter((m) => !m.problem), [images]);
  const resolved = useResolvedMedia(stored);
  const [open, setOpen] = React.useState<string | null>(null);
  const opener = React.useRef<HTMLElement | null>(null);
  const creating = creation?.state === "creating";
  // Only a reader who saw the wait sees the reveal; after a reload the image is just there.
  const [watched, setWatched] = React.useState(creating);
  if (creating && !watched) setWatched(true);

  const problems = images
    .filter((m) => m.problem)
    .map((m) => <FailedTile key={m.id} media={m} label={m.problem} />);
  if (!creation && stored.length > 1)
    return (
      <div className="flex flex-col gap-2">
        {/* The space stays while a file loads, so the chat does not jump. */}
        <div className="min-h-[7.5rem]">
          <MediaTiles media={stored} />
        </div>
        {problems}
      </div>
    );

  const ready = resolved.filter((m) => m.status !== "failed");
  const openIndex = ready.findIndex((m) => m.id === open);
  const noImage = creation && !creating && images.length === 0;
  const shown: readonly MediaAttachment[] = creating
    ? [{ id: "creating", name: creation.label, kind: "image", url: "" }]
    : stored.map((m) => resolved.find((r) => r.id === m.id) ?? { ...m, url: "" });
  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex flex-wrap items-start gap-2">
        {shown.map((m, i) => (
          // The index keeps the first image in the frame of its wait.
          <ChatImage
            key={i}
            media={m}
            size="large"
            alt={(creation && caption) || m.name}
            creating={creating}
            reveal={watched}
            onOpen={(e) => {
              opener.current = e.currentTarget;
              setOpen(m.id);
            }}
          />
        ))}
        {problems}
        {noImage && (
          <FailedTile
            media={{ id: "none", name: creation.label, kind: "image", url: "" }}
            label={creation.label}
            quiet={creation.state === "cancelled"}
          />
        )}
      </div>
      {caption && !creating && (
        <p dir="auto" className="line-clamp-2 max-w-prose text-xs text-muted-foreground">
          {caption}
        </p>
      )}
      <MediaViewer
        media={ready}
        index={openIndex < 0 ? null : openIndex}
        onIndex={(i) => setOpen(ready[i]?.id ?? null)}
        onClose={() => setOpen(null)}
        returnFocus={opener}
      />
    </div>
  );
}
