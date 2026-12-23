"use client";

/**
 * Images, color swatches and file links inside a chat message, matched to the
 * Claude and Codex apps: a remote image loads only after a click that names
 * its host (the click shows that one image), a run of images is a grid that opens a viewer, a hex color gets a
 * swatch, and a file path in inline code opens the file.
 */

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { CaretLeft, CaretRight, Image as ImageIcon } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogTitle } from "@/shared/ui/primitives/dialog";
import { FileLinkMenu, type FileTarget } from "./file-actions";
import { isInlineImageSrc, remoteImageHost } from "./markdown-source";

// The image URLs the reader chose to load, for this page load. The choice is
// per URL, not per host: a later reply could put data in a new URL's query on
// an approved host and send it out without a click.
const shownImages = new Set<string>();
const imageListeners = new Set<() => void>();

function subscribeImages(onChange: () => void) {
  imageListeners.add(onChange);
  return () => imageListeners.delete(onChange);
}

function showImage(src: string) {
  shownImages.add(src);
  for (const listener of imageListeners) listener();
}

/** The images of one message, in order, so the viewer can step through them. */
export interface ImageGallery {
  images: Array<{ src: string; alt: string }>;
  open: (index: number) => void;
}

export const ImageGalleryContext = React.createContext<ImageGallery | null>(null);

/**
 * One Markdown image. A data image shows at once. An https image waits for a
 * click on a button that names its host, then loads with no referrer. Any
 * other source, and an image that fails, shows "Image unavailable".
 *
 * Args:
 *   src: The image URL from the Markdown.
 *   alt: Its alt text.
 *   index: Its place in the message's gallery; a click opens the viewer there.
 *   inViewer: The image is in the viewer, so it fills the view and is not a button.
 */
export function MarkdownImage({
  src,
  alt,
  index,
  inViewer = false,
}: {
  src: string;
  alt: string;
  index?: number;
  inViewer?: boolean;
}) {
  const gallery = React.useContext(ImageGalleryContext);
  const host = isInlineImageSrc(src) ? null : remoteImageHost(src);
  const shown = React.useSyncExternalStore(
    subscribeImages,
    () => host !== null && shownImages.has(src),
    () => false,
  );
  const [failed, setFailed] = React.useState(false);
  if (failed || (!isInlineImageSrc(src) && host === null)) {
    return (
      <span className="md-image-note" role="img" aria-label={alt || undefined}>
        <ImageIcon className="size-4" aria-hidden="true" />
        {msg("shared.agent.image_unavailable")}
      </span>
    );
  }
  if (host !== null && !shown) {
    return (
      <button
        type="button"
        className="md-image-note"
        onClick={(e) => {
          // The image may sit in a Markdown link; the click only shows it.
          e.preventDefault();
          showImage(src);
        }}
      >
        <ImageIcon className="size-4" aria-hidden="true" />
        <span className="min-w-0 truncate">
          {msg("shared.agent.show_image_from", { host })}
          {alt ? `: ${alt}` : ""}
        </span>
      </button>
    );
  }
  const img = (
    <img
      src={src}
      alt={alt}
      loading="lazy"
      referrerPolicy="no-referrer"
      className={inViewer ? "max-h-[80vh] max-w-full object-contain" : undefined}
      onError={() => setFailed(true)}
    />
  );
  if (inViewer || !gallery || index === undefined) return img;
  return (
    <button
      type="button"
      className="md-image-button"
      aria-label={msg("shared.agent.zoom_image", { alt: alt || "" })}
      onClick={(e) => {
        e.preventDefault();
        gallery.open(index);
      }}
    >
      {img}
    </button>
  );
}

/**
 * The image viewer of one message, with previous and next, as in Codex.
 *
 * Args:
 *   images: The message's images, in order.
 *   index: The image shown; null closes the viewer.
 *   onIndex: Called with the next index, or null to close.
 */
export function ImageViewer({
  images,
  index,
  onIndex,
}: {
  images: ImageGallery["images"];
  index: number | null;
  onIndex: (index: number | null) => void;
}) {
  const image = index === null ? undefined : images[index];
  const step = (by: number) => {
    if (index === null || images.length < 2) return;
    onIndex((index + by + images.length) % images.length);
  };
  return (
    <Dialog open={image !== undefined} onOpenChange={(open) => !open && onIndex(null)}>
      <DialogContent
        aria-describedby={undefined}
        className="flex w-fit max-w-[calc(100%-2rem)] items-center justify-center px-4 pt-12 pb-6 sm:max-w-[90vw]"
        onKeyDown={(e) => {
          if (e.key === "ArrowLeft") step(-1);
          if (e.key === "ArrowRight") step(1);
        }}
      >
        <DialogTitle className="sr-only">
          {image?.alt || msg("shared.agent.image_viewer")}
        </DialogTitle>
        {image && <MarkdownImage key={index} src={image.src} alt={image.alt} inViewer />}
        {images.length > 1 && (
          <div dir="ltr" className="absolute top-3 start-3 flex gap-1">
            <Button
              variant="ghost"
              size="icon-xs"
              aria-label={msg("shared.agent.previous_image")}
              onClick={() => step(-1)}
            >
              <CaretLeft className="size-3.5" aria-hidden="true" />
            </Button>
            <Button
              variant="ghost"
              size="icon-xs"
              aria-label={msg("shared.agent.next_image")}
              onClick={() => step(1)}
            >
              <CaretRight className="size-3.5" aria-hidden="true" />
            </Button>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}

/** A 12px square of a hex color, after the text that names it, as in Codex. */
export function HexSwatch({ hex }: { hex: string }) {
  return (
    <span
      data-hex-color-swatch=""
      aria-hidden="true"
      className="ms-1 inline-block size-3 rounded-[3px] border border-foreground/20 align-[-0.08em]"
      style={{ backgroundColor: hex }}
    />
  );
}

/** Opens file paths that a message names; the chat panel sets it when it can open them. */
export interface FileLinks {
  /** Whether this path can open here, such as a file attached to the chat. */
  canOpen: (path: string) => boolean;
  /** Open the file; `reveal` shows it in Finder instead (Cmd-click in the Mac app). */
  open: (path: string, line: number | null, reveal: boolean) => void;
  /** The path opens on this computer, so Cmd-click can show it in Finder. */
  local: boolean;
  /** The file behind a path, for the link's right-click menu. */
  target: (path: string) => FileTarget;
}

export const FileLinkContext = React.createContext<FileLinks | null>(null);

/**
 * Inline code that names a file, drawn as a link that opens it, as in Claude.
 *
 * Args:
 *   text: The inline code, such as `src/app.ts:42`.
 *   path: The file path in it.
 *   line: Its line number, if it names one.
 *   links: Where the file opens.
 */
export function FileLinkCode({
  text,
  path,
  line,
  links,
}: {
  text: string;
  path: string;
  line: number | null;
  links: FileLinks;
}) {
  return (
    <code dir="ltr" className="md-file-link">
      <FileLinkMenu target={() => links.target(path)}>
        <button
          type="button"
          title={links.local ? msg("shared.agent.open_file_local_hint") : undefined}
          aria-label={msg("shared.agent.open_file", { path })}
          onClick={(e) => {
            // The path may sit in a Markdown link; one click must not also follow it.
            e.preventDefault();
            links.open(path, line, links.local && (e.metaKey || e.ctrlKey));
          }}
        >
          {text}
        </button>
      </FileLinkMenu>
    </code>
  );
}
