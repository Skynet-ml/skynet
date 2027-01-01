"use client";

/**
 * Images, color swatches and file links inside a chat message, matched to the
 * Claude and Codex apps: a remote image loads only after a click that names
 * its host (the click shows that one image), a run of images is a grid that opens a viewer, a hex color gets a
 * swatch, and a file path in inline code opens the file.
 */

import * as React from "react";

import { parseFileHref } from "@/shared/lib/file-links";
import { msg } from "@/shared/lib/messages";
import { Image as ImageIcon } from "@/shared/ui/icons";
import { FileLinkMenu, type FileTarget } from "./file-actions";
import { isInlineImageSrc, remoteImageHost } from "./markdown-source";
import { ChatImage, MediaViewer } from "./media-attachments";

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

/** Reads an image file of this computer as a data URL; the chat panel sets it when it can read them. */
export const LocalImageContext = React.createContext<((path: string) => Promise<string>) | null>(null);

/** The path in an image source that names a file, or null for a web address. */
export function localImagePath(src: string): string | null {
  return parseFileHref(src.replace(/^file:\/\/(?=\/)/i, ""))?.path ?? null;
}

/** An image file of this computer. A click opens it in the viewer. */
function LocalImage({
  path,
  alt,
  load,
}: {
  path: string;
  alt: string;
  load: (path: string) => Promise<string>;
}) {
  // An empty URL keeps the loading frame; null shows the failure.
  const [url, setUrl] = React.useState<string | null>("");
  const [open, setOpen] = React.useState<number | null>(null);
  React.useEffect(() => {
    let gone = false;
    void load(path)
      .catch(() => null)
      .then((read) => !gone && setUrl(read));
    return () => {
      gone = true;
    };
  }, [path, load]);
  const name = alt || msg("shared.agent.media_preview_image");
  return (
    <>
      <ChatImage
        media={{
          id: path,
          name,
          kind: "image",
          url: url ?? "",
          problem: msg("shared.agent.image_unavailable"),
          ...(url === null ? { status: "failed" as const } : {}),
        }}
        size="large"
        alt={alt}
        onOpen={(e) => {
          e.preventDefault();
          setOpen(0);
        }}
      />
      {url && (
        <MediaViewer
          media={[{ id: path, name, kind: "image", url }]}
          index={open}
          onIndex={setOpen}
          onClose={() => setOpen(null)}
        />
      )}
    </>
  );
}

/**
 * One Markdown image. A data image shows at once. An https image waits for a
 * click on a button that names its host, then loads with no referrer. A file
 * of this computer shows where the chat can read it. Any other source, and an
 * image that fails, shows "Image unavailable".
 *
 * Args:
 *   src: The image URL from the Markdown.
 *   alt: Its alt text.
 *   index: Its place in the message's gallery; a click opens the viewer there.
 */
export function MarkdownImage({ src, alt, index }: { src: string; alt: string; index?: number }) {
  const gallery = React.useContext(ImageGalleryContext);
  const loadLocal = React.useContext(LocalImageContext);
  const host = isInlineImageSrc(src) ? null : remoteImageHost(src);
  const shown = React.useSyncExternalStore(
    subscribeImages,
    () => host !== null && shownImages.has(src),
    () => false,
  );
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
  const blocked = !isInlineImageSrc(src) && host === null;
  const path = blocked && loadLocal ? localImagePath(src) : null;
  if (path && loadLocal) return <LocalImage key={path} path={path} alt={alt} load={loadLocal} />;
  return (
    <ChatImage
      key={src}
      media={{
        id: src,
        name: alt || msg("shared.agent.media_preview_image"),
        kind: "image",
        url: src,
        problem: msg("shared.agent.image_unavailable"),
        ...(blocked ? { status: "failed" as const } : {}),
      }}
      size="large"
      alt={alt}
      onOpen={
        gallery && index !== undefined
          ? (e) => {
              e.preventDefault();
              gallery.open(index);
            }
          : undefined
      }
    />
  );
}

/**
 * The viewer of one message's images. It pages through the images that show in the message;
 * a remote image that the reader did not load stays out, so the viewer never loads it.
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
  if (!images.length) return null;
  const media = images.flatMap(({ src, alt }, i) =>
    isInlineImageSrc(src) || shownImages.has(src)
      ? [{ id: String(i), name: alt || msg("shared.agent.media_preview_image"), kind: "image" as const, url: src }]
      : [],
  );
  const at = media.findIndex((m) => m.id === String(index));
  return (
    <MediaViewer
      media={media}
      index={at < 0 ? null : at}
      onIndex={(i) => onIndex(Number(media[i]?.id))}
      onClose={() => onIndex(null)}
    />
  );
}

/** A 12px square of a hex color, after the text that names it, as in Codex. */
export function HexSwatch({ hex }: { hex: string }) {
  return (
    <span
      data-hex-color-swatch=""
      aria-hidden="true"
      className="ms-1 inline-block size-3 border border-foreground/20 align-[-0.08em]"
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
  const press = React.useRef<{ x: number; y: number; touch: boolean; up: boolean } | null>(null);
  // An inline span, not a button: a button is one box, so a long path could not
  // wrap inside its chip, and the touch rule for buttons made its row 44px high.
  return (
    <code dir="ltr" className="md-file-link">
      <FileLinkMenu target={() => ({ ...links.target(path), line: line ?? undefined })}>
        <span
          role="button"
          tabIndex={0}
          className="rounded-sm focus-visible:ring-2 focus-visible:ring-ring"
          title={links.local ? msg("shared.agent.open_file_local_hint") : undefined}
          aria-label={msg("shared.agent.open_file", { path })}
          onPointerDown={(e) => {
            const touch = e.pointerType === "touch";
            press.current = { x: e.clientX, y: e.clientY, touch, up: false };
          }}
          onPointerUp={() => {
            if (press.current) press.current.up = true;
          }}
          onContextMenu={(e) => {
            // A tap on selected text asks for the menu after the finger is up, and
            // the menu would take the click. A long press asks while it is down.
            if (press.current?.touch && press.current.up) e.preventDefault();
          }}
          onClick={(e) => {
            // The path may sit in a Markdown link; one click must not also follow it.
            e.preventDefault();
            const from = press.current;
            press.current = null;
            // The end of a drag that selects the name is not a click on it. A click
            // from a script or assistive technology has detail 0. A finger moves a
            // little in a normal tap, and a touch drag scrolls.
            if (
              from &&
              !from.touch &&
              e.detail > 0 &&
              Math.hypot(e.clientX - from.x, e.clientY - from.y) > 4 &&
              window.getSelection()?.isCollapsed === false
            )
              return;
            links.open(path, line, links.local && (e.metaKey || e.ctrlKey));
          }}
          onKeyDown={(e) => {
            if (e.target !== e.currentTarget || (e.key !== "Enter" && e.key !== " ")) return;
            e.preventDefault();
            if (!e.repeat) links.open(path, line, links.local && (e.metaKey || e.ctrlKey));
          }}
        >
          {text.split(/([/\\])/).map((part, i) => (
            <React.Fragment key={i}>
              {part}
              {i % 2 === 1 && <wbr />}
            </React.Fragment>
          ))}
        </span>
      </FileLinkMenu>
    </code>
  );
}
