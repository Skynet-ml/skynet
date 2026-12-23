"use client";

/**
 * What a reader can do with one project file: open it in its default app,
 * download it, copy the file itself, or copy its path. One list feeds the
 * right-click menu on a file link, the file dialog and the panel's file menu.
 */

import * as React from "react";
import { toast } from "react-toastify";

import { apiUrl, fetchWithAuthRetry } from "@/shared/lib/api";
import {
  FILE_BYTES_MAX,
  FileReadError,
  rawFilePath,
  readBytes,
  type FileSource,
} from "@/shared/lib/file-source";
import { formatMsg, msg } from "@/shared/lib/messages";
import { ArrowSquareOut, Copy, DownloadSimple } from "@/shared/ui/icons";
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuTrigger,
} from "@/shared/ui/primitives/context-menu";

/** One file, and where its bytes come from. */
export interface FileTarget {
  /** The path from the project root. */
  path: string;
  /** The path that "Copy full path" copies. */
  full: string;
  /** False for a path outside the project: only its full path can be copied. */
  inside: boolean;
  /** Where the bytes are, or null when only `text` has them. */
  source: FileSource | null;
  /** Text that is newer than the source, such as a draft's change. */
  text?: string;
}

type FileActionId =
  | "open_default"
  | "download"
  | "copy_file"
  | "copy_image"
  | "copy_relative"
  | "copy_full";

export interface FileAction {
  id: FileActionId;
  label: string;
  icon: React.ReactNode;
  disabled: boolean;
  run: () => void;
}

const nameOf = (path: string) => path.slice(path.lastIndexOf("/") + 1);

const IMAGE_TYPES: Readonly<Record<string, string>> = {
  png: "image/png",
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  gif: "image/gif",
  webp: "image/webp",
  avif: "image/avif",
  bmp: "image/bmp",
  ico: "image/x-icon",
};

/** The type of a file that the browser can draw from its bytes, or null. */
export function drawnType(path: string): string | null {
  const ext = nameOf(path).split(".").pop()!.toLowerCase();
  return ext === "pdf" ? "application/pdf" : (IMAGE_TYPES[ext] ?? null);
}

const isImage = (path: string) => drawnType(path)?.startsWith("image/") ?? false;

/** Read a file's bytes from its source. */
export async function fetchFile(
  source: FileSource,
  path: string,
  signal: AbortSignal,
  onProgress?: (percent: number | null) => void,
): Promise<Uint8Array<ArrayBuffer>> {
  const res = await fetchWithAuthRetry(apiUrl(rawFilePath(source, path)), { signal });
  return readBytes(res, onProgress);
}

function Progress({
  name,
  percent,
  onCancel,
}: {
  name: string;
  percent: number | null;
  onCancel: () => void;
}) {
  return (
    <span className="flex items-center gap-3">
      <span className="min-w-0 flex-1 break-words">
        {formatMsg("shared.file.copying", {
          name,
          percent: percent === null ? "" : `${percent}%`,
        }).trim()}
      </span>
      <button
        type="button"
        onClick={onCancel}
        className="shrink-0 text-sm font-medium underline underline-offset-2"
      >
        {msg("shared.agent.cancel")}
      </button>
    </span>
  );
}

type FailedKey = "shared.file.copy_failed" | "shared.file.download_failed";

function reportFailure(
  err: unknown,
  failed: FailedKey,
  toastId?: ReturnType<typeof toast.loading>,
) {
  const text =
    err instanceof FileReadError && err.reason === "too_large"
      ? formatMsg("shared.file.too_large", { limit: FILE_BYTES_MAX / 1024 / 1024 })
      : msg(failed);
  if (toastId === undefined) toast.error(text);
  else
    toast.update(toastId, {
      render: text,
      type: "error",
      isLoading: false,
      autoClose: 5000,
      closeButton: true,
    });
}

/** Get a file's bytes behind a toast with its progress and a Cancel button, then use them. */
async function withBytes(
  target: FileTarget,
  failed: FailedKey,
  finish: (bytes: Uint8Array<ArrayBuffer>) => Promise<string | null>,
): Promise<void> {
  const name = nameOf(target.path);
  const stop = new AbortController();
  const bar = (percent: number | null) => (
    <Progress name={name} percent={percent} onCancel={() => stop.abort()} />
  );
  let id: ReturnType<typeof toast.loading> | undefined;
  try {
    let bytes: Uint8Array<ArrayBuffer>;
    if (target.text !== undefined) bytes = new TextEncoder().encode(target.text);
    else {
      if (!target.source) throw new FileReadError("failed");
      const shown = toast.loading(bar(null));
      id = shown;
      let last: number | null = null;
      bytes = await fetchFile(target.source, target.path, stop.signal, (percent) => {
        if (percent === last) return;
        last = percent;
        toast.update(shown, { render: bar(percent) });
      });
      // A cancel after the last byte still counts: nothing reaches the disk or the clipboard.
      stop.signal.throwIfAborted();
    }
    const done = await finish(bytes);
    if (done === null) {
      if (id !== undefined) toast.dismiss(id);
    } else if (id === undefined) toast.success(done);
    else
      toast.update(id, {
        render: done,
        type: "success",
        isLoading: false,
        autoClose: 3000,
        closeButton: true,
      });
  } catch (err) {
    if (stop.signal.aborted) toast.dismiss(id);
    else reportFailure(err, failed, id);
  }
}

function save(bytes: Uint8Array<ArrayBuffer>, name: string) {
  const url = URL.createObjectURL(new Blob([bytes]));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

async function copyFile(target: FileTarget): Promise<void> {
  const desktop = window.skynetDesktop;
  const { source } = target;
  if (source?.kind === "local" && target.text === undefined && desktop?.copyFile) {
    // The Mac app copies the file in place, so its size does not matter.
    if (await desktop.copyFile(source.folder, target.path).catch(() => false))
      toast.success(msg("shared.file.copied_file"));
    else toast.error(msg("shared.file.copy_failed"));
    return;
  }
  await withBytes(target, "shared.file.copy_failed", async (bytes) => {
    if (!(await desktop?.copyReceivedFile?.(nameOf(target.path), bytes)))
      throw new FileReadError("failed");
    return msg("shared.file.copied_file");
  });
}

/** Browsers take only PNG images on the clipboard, so any other image is drawn again as one. */
async function asPng(bytes: Uint8Array<ArrayBuffer>, type: string): Promise<Blob> {
  const blob = new Blob([bytes], { type });
  if (type === "image/png") return blob;
  const bitmap = await createImageBitmap(blob);
  const canvas = document.createElement("canvas");
  canvas.width = bitmap.width;
  canvas.height = bitmap.height;
  canvas.getContext("2d")?.drawImage(bitmap, 0, 0);
  bitmap.close();
  return new Promise((resolve, reject) =>
    canvas.toBlob((png) => (png ? resolve(png) : reject(new FileReadError("failed"))), "image/png"),
  );
}

async function copyImage(target: FileTarget): Promise<void> {
  const { source, path } = target;
  if (!source) return;
  try {
    // The clipboard takes the promise, so the write still belongs to the user's click.
    const png = fetchFile(source, path, new AbortController().signal).then((bytes) =>
      asPng(bytes, drawnType(path)!),
    );
    await navigator.clipboard.write([new ClipboardItem({ "image/png": png })]);
  } catch (err) {
    reportFailure(err, "shared.file.copy_failed");
  }
}

function copyText(text: string) {
  navigator.clipboard.writeText(text).catch(() => toast.error(msg("shared.file.copy_failed")));
}

/** Open a file in its default app, or show it in Finder; a toast says when that fails. */
export function openInDefaultApp(folder: string, path: string, reveal = false) {
  void window.skynetDesktop?.openFile?.(folder, path, reveal).then((ok) => {
    if (!ok) toast.error(msg("shared.agent.open_file_failed", { path }));
  });
}

/**
 * List what the reader can do with a file here.
 *
 * Copy file shows only in the Mac app: a web page cannot put a file on the
 * system clipboard. A browser can copy an image as an image.
 *
 * Args:
 *   target: The file.
 *
 * Returns:
 *   The actions, in menu order.
 */
export function fileActions(target: FileTarget): FileAction[] {
  const desktop = typeof window === "undefined" ? undefined : window.skynetDesktop;
  const { source, inside, path } = target;
  const local = source?.kind === "local" ? source.folder : null;
  const readable = inside && (source !== null || target.text !== undefined);
  const copy = <Copy aria-hidden />;
  const list: FileAction[] = [];
  const add = (
    id: FileActionId,
    icon: React.ReactNode,
    disabled: boolean,
    run: FileAction["run"],
  ) => list.push({ id, label: msg(`shared.file.${id}`), icon, disabled, run });

  if (local && desktop?.openFile)
    add("open_default", <ArrowSquareOut aria-hidden />, !inside, () =>
      openInDefaultApp(local, path),
    );
  add("download", <DownloadSimple aria-hidden />, !readable, () => {
    void withBytes(target, "shared.file.download_failed", async (bytes) => {
      save(bytes, nameOf(path));
      return null;
    });
  });
  if (desktop?.copyReceivedFile) add("copy_file", copy, !readable, () => void copyFile(target));
  else if (source && isImage(path) && typeof ClipboardItem !== "undefined")
    add("copy_image", copy, !inside, () => void copyImage(target));
  add("copy_relative", copy, !inside, () => copyText(path));
  add("copy_full", copy, false, () => copyText(target.full));
  return list;
}

/** The right-click menu of a file link. It also opens with the Menu key and Shift+F10. */
export function FileLinkMenu({
  target,
  children,
}: {
  /** Reads the file when the menu opens, so a message with many links stays cheap. */
  target: () => FileTarget;
  children: React.ReactElement;
}) {
  const [actions, setActions] = React.useState<FileAction[]>([]);
  return (
    <ContextMenu onOpenChange={(open) => open && setActions(fileActions(target()))}>
      <ContextMenuTrigger
        asChild
        onKeyDown={(e) => {
          // macOS sends no contextmenu event for these keys.
          if (e.defaultPrevented) return;
          if (e.key !== "ContextMenu" && !(e.shiftKey && e.key === "F10")) return;
          e.preventDefault();
          const box = e.currentTarget.getBoundingClientRect();
          e.currentTarget.dispatchEvent(
            new MouseEvent("contextmenu", {
              bubbles: true,
              cancelable: true,
              clientX: box.left,
              clientY: box.bottom,
            }),
          );
        }}
      >
        {children}
      </ContextMenuTrigger>
      <ContextMenuContent className="min-w-52">
        {actions.map((action) => (
          <ContextMenuItem key={action.id} disabled={action.disabled} onSelect={action.run}>
            <span className="flex size-4 shrink-0 items-center justify-center text-muted-foreground [&>svg]:size-4">
              {action.icon}
            </span>
            {action.label}
          </ContextMenuItem>
        ))}
      </ContextMenuContent>
    </ContextMenu>
  );
}
