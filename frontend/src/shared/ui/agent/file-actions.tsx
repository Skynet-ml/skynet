"use client";

/**
 * What a reader can do with one project file: open it in its default app,
 * download it, copy the file itself, or copy its path. One list feeds the
 * right-click menu on a file link, the file dialog and the panel's file menu.
 */

import * as React from "react";
import { toast } from "react-toastify";

import { apiUrl, fetchWithAuthRetry } from "@/shared/lib/api";
import { canOpenInEditor, loadEditors, openWithEditor } from "@/shared/lib/desktop-editors";
import { baseName } from "@/shared/lib/file-links";
import {
  FILE_BYTES_MAX,
  FileReadError,
  rawFilePath,
  readBytes,
  type FileSource,
} from "@/shared/lib/file-source";
import { formatMsg, msg } from "@/shared/lib/messages";
import { ArrowSquareOut, Copy, DownloadSimple } from "@/shared/ui/icons";
import { OpenInEditorItems } from "@/shared/ui/agent/open-in-editor-items";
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
  /** The line, from 1, that an editor opens at. */
  line?: number;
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
  const ext = baseName(path).split(".").pop()!.toLowerCase();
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

/** Why a copy stopped: the reader copied something else. It then ends without a message. */
const REPLACED = new DOMException("A newer copy replaced this one", "AbortError");

let copying: { stop: AbortController; ended: Promise<void> } | null = null;

/**
 * Run a clipboard write as the newest one. It stops an older copy and waits
 * for its end, so a slow copy can never replace a newer choice.
 *
 * Args:
 *   run: Writes the clipboard. It must stop when the signal of `stop` aborts.
 */
export async function ownClipboard(run: (stop: AbortController) => Promise<void>): Promise<void> {
  const older = copying;
  const stop = new AbortController();
  let end!: () => void;
  const mine = { stop, ended: new Promise<void>((resolve) => (end = resolve)) };
  copying = mine;
  try {
    // With no older copy, the write starts in the click itself: Safari needs that.
    if (older) {
      older.stop.abort(REPLACED);
      await older.ended;
    }
    if (!stop.signal.aborted) await run(stop);
  } finally {
    if (copying === mine) copying = null;
    end();
  }
}

/** Get a file's bytes behind a toast with its progress and a Cancel button, then use them. */
async function withBytes(
  target: FileTarget,
  failed: FailedKey,
  finish: (bytes: Uint8Array<ArrayBuffer>) => Promise<string | null>,
  stop = new AbortController(),
): Promise<void> {
  const name = baseName(target.path);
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
    // A reader who cancels too late still learns that the clipboard has the file.
    if (done === null || stop.signal.reason === REPLACED) {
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
    if (stop.signal.aborted) {
      if (id !== undefined) toast.dismiss(id);
    } else reportFailure(err, failed, id);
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

async function copyFile(target: FileTarget, stop: AbortController): Promise<void> {
  const desktop = window.skynetDesktop;
  const { source } = target;
  if (source?.kind === "local" && target.text === undefined && desktop?.copyFile) {
    // The Mac app copies the file in place, so its size does not matter.
    const done = await desktop.copyFile(source.folder, target.path).catch(() => false);
    if (stop.signal.aborted) return;
    if (done) toast.success(msg("shared.file.copied_file"));
    else toast.error(msg("shared.file.copy_failed"));
    return;
  }
  const finish = async (bytes: Uint8Array<ArrayBuffer>) => {
    if (!(await desktop?.copyReceivedFile?.(baseName(target.path), bytes)))
      throw new FileReadError("failed");
    return msg("shared.file.copied_file");
  };
  await withBytes(target, "shared.file.copy_failed", finish, stop);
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

async function copyImage(target: FileTarget, { signal }: AbortController): Promise<void> {
  const { source, path } = target;
  if (!source) return;
  try {
    // The clipboard takes the promise, so the write still belongs to the user's click.
    const png = fetchFile(source, path, signal)
      .then((bytes) => asPng(bytes, drawnType(path)!))
      .then((blob) => {
        signal.throwIfAborted();
        return blob;
      });
    await navigator.clipboard.write([new ClipboardItem({ "image/png": png })]);
  } catch (err) {
    if (!signal.aborted) reportFailure(err, "shared.file.copy_failed");
  }
}

async function copyText(text: string, { signal }: AbortController): Promise<void> {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    if (!signal.aborted) toast.error(msg("shared.file.copy_failed"));
  }
}

/** Open a file in its default app, or show it in Finder; a toast says when that fails. */
export function openInDefaultApp(folder: string, path: string, reveal = false) {
  void window.skynetDesktop?.openFile?.(folder, path, reveal).then((ok) => {
    if (!ok) toast.error(msg("shared.agent.open_file_failed", { path }));
  });
}

/**
 * Open a picked folder, or a file inside it, in a code editor; a toast says when that fails.
 *
 * Args:
 *   folder: The picked folder.
 *   path: The file from the folder, or null for the folder itself.
 *   line: The file's line, from 1.
 *   editor: The editor to use and to remember; null uses the remembered one.
 */
export function openInEditor(
  folder: string,
  path: string | null = null,
  line: number | null = null,
  editor: string | null = null,
) {
  void openWithEditor(folder, path, line, editor)
    .catch(() => false)
    .then((ok) => {
      if (ok === "no_ssh") toast.error(msg("open_in_editor.no_ssh"));
      else if (ok === "over_ssh") toast.info(msg("open_in_editor.over_ssh"));
      else if (!ok) toast.error(formatMsg("shared.file.open_editor_failed", { path: path ?? folder }));
      else if (editor) void loadEditors();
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
  const own = (run: (stop: AbortController) => Promise<void>) => () => void ownClipboard(run);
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
      save(bytes, baseName(path));
      return null;
    });
  });
  if (desktop?.copyReceivedFile)
    add(
      "copy_file",
      copy,
      !readable,
      own((stop) => copyFile(target, stop)),
    );
  else if (source && isImage(path) && typeof ClipboardItem !== "undefined")
    add(
      "copy_image",
      copy,
      !inside,
      own((stop) => copyImage(target, stop)),
    );
  add(
    "copy_relative",
    copy,
    !inside,
    own((stop) => copyText(path, stop)),
  );
  add(
    "copy_full",
    copy,
    false,
    own((stop) => copyText(target.full, stop)),
  );
  return list;
}

/**
 * The rows that open a file in an editor or show it in the file manager. They show
 * only for a file on this computer. The desktop app or the backend checks that the file is in its folder.
 */
function FileEditorRows({
  target: { source, path, line, inside },
  menu,
  className,
}: {
  target: FileTarget;
  menu: "context" | "dropdown";
  className?: string;
}) {
  const desktop = typeof window === "undefined" ? undefined : window.skynetDesktop;
  const canOpen = canOpenInEditor();
  if (source?.kind !== "local" || (!desktop && !canOpen)) return null;
  const { folder } = source;
  return (
    <OpenInEditorItems
      menu={menu}
      itemClassName={className}
      disabled={!inside}
      onOpen={canOpen ? (editor) => openInEditor(folder, path, line ?? null, editor) : undefined}
      onShowInFiles={desktop?.openFile && (() => openInDefaultApp(folder, path, true))}
    />
  );
}

/** The rows of a file's menu: open it, then its editors and Finder, then download and copy. */
export function FileMenuRows({
  target,
  menu,
  className,
  row,
}: {
  target: FileTarget;
  menu: "context" | "dropdown";
  /** The look of each row, when the menu has its own. */
  className?: string;
  row: (action: FileAction) => React.ReactNode;
}) {
  const actions = fileActions(target);
  const opens = (action: FileAction) => action.id === "open_default";
  return (
    <>
      {actions.filter(opens).map(row)}
      <FileEditorRows target={target} menu={menu} className={className} />
      {actions.filter((action) => !opens(action)).map(row)}
    </>
  );
}

const ROW_ICON =
  "flex size-4 shrink-0 items-center justify-center text-muted-foreground [&>svg]:size-4";

/** The rows of a link's menu. They mount when the menu opens, so the file is read only then. */
function LinkMenuRows({ target }: { target: () => FileTarget }) {
  return (
    <FileMenuRows
      target={target()}
      menu="context"
      row={(action) => (
        <ContextMenuItem key={action.id} disabled={action.disabled} onSelect={action.run}>
          <span className={ROW_ICON}>{action.icon}</span>
          {action.label}
        </ContextMenuItem>
      )}
    />
  );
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
  return (
    <ContextMenu>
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
        <LinkMenuRows target={target} />
      </ContextMenuContent>
    </ContextMenu>
  );
}
