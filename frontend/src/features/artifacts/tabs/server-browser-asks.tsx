"use client";

/* What a page of the engine's browser asks of the user: an answer, a file, a choice, or a place for a download. */

import * as React from "react";

import { engineCall } from "@/features/local-engine";
import type { BrowserPageEvent, BrowserPageInput, MediaFile } from "@/features/local-engine/types";
import { formatBytes } from "@/shared/lib/formatters";
import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { X } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { usePairedMay } from "@/shared/hooks/use-paired-may";

import { saveFile } from "../lib/visual-browser";

type Event<T extends BrowserPageEvent["type"]> = Extract<BrowserPageEvent, { type: T }>;
type Dialog = NonNullable<Event<"control">["dialog"]>;

const CARD = "w-full max-w-sm space-y-3 border border-border bg-popover p-4 text-[13px] text-popover-foreground shadow-lg";

const reasonOf = (error: unknown) => (error instanceof Error && error.message) || msg("errors.generic");

/** A card over the page. The page waits for its answer, and the rest of the app does not. */
function Ask({ label, role, children }: { label: string; role: "dialog" | "alertdialog"; children: React.ReactNode }) {
  return (
    <div className="absolute inset-0 z-10 flex items-center justify-center overflow-auto bg-background/60 p-4">
      <div role={role} aria-label={label} className={CARD}>
        <p className="font-medium">{label}</p>
        {children}
      </div>
    </div>
  );
}

/** A message, a question or a sign-in of the page. Give it the id of the dialog as its key: no answer moves to the next one. */
export function PageDialog({
  dialog,
  mine,
  send,
}: {
  dialog: Dialog;
  mine: boolean;
  send: (input: BrowserPageInput) => void;
}) {
  const signIn = dialog.authChallengeId;
  const [text, setText] = React.useState(dialog.defaultValue ?? "");
  const [name, setName] = React.useState("");
  const [password, setPassword] = React.useState("");
  const answer = (accept: boolean) =>
    send({
      type: "dialog",
      dialogId: dialog.dialogId,
      accept,
      ...(signIn && { authChallengeId: signIn }),
      ...(accept && signIn && { username: name, password }),
      ...(accept && dialog.type === "prompt" && { promptText: text }),
    });
  const asks = dialog.type !== "alert" || Boolean(signIn);
  return (
    <Ask role="alertdialog" label={msg(signIn ? "agent.browser.page_sign_in" : "agent.browser.page_says")}>
      <p dir="auto" className="max-h-40 overflow-auto whitespace-pre-wrap break-words">
        {dialog.message}
      </p>
      <form
        className="space-y-3"
        onSubmit={(event) => {
          event.preventDefault();
          answer(true);
        }}
      >
        {signIn && (
          <>
            <Input
              dir="ltr"
              autoFocus
              autoComplete="off"
              disabled={!mine}
              aria-label={msg("agent.browser.page_user")}
              placeholder={msg("agent.browser.page_user")}
              value={name}
              onChange={(event) => setName(event.target.value)}
            />
            <Input
              dir="ltr"
              type="password"
              autoComplete="off"
              disabled={!mine}
              aria-label={msg("agent.browser.page_password")}
              placeholder={msg("agent.browser.page_password")}
              value={password}
              onChange={(event) => setPassword(event.target.value)}
            />
          </>
        )}
        {dialog.type === "prompt" && (
          <Input
            dir="auto"
            autoFocus
            disabled={!mine}
            aria-label={msg("agent.browser.page_answer")}
            value={text}
            onChange={(event) => setText(event.target.value)}
          />
        )}
        {!mine && <p className="text-muted-foreground">{msg("agent.browser.control_to_answer")}</p>}
        <div className="flex justify-end gap-2">
          {asks && (
            <Button type="button" variant="outline" size="sm" disabled={!mine} onClick={() => answer(false)}>
              {msg("shared.agent.cancel")}
            </Button>
          )}
          <Button type="submit" size="sm" disabled={!mine}>
            {msg("agent.browser.page_ok")}
          </Button>
        </div>
      </form>
    </Ask>
  );
}

const base64Of = (file: Blob) =>
  new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).replace(/^[^,]*,/, ""));
    reader.onerror = () => reject(new Error(msg("errors.generic")));
    reader.readAsDataURL(file);
  });

/** The page asks for files. They go to the computer of the engine, and from there to the page. */
export function FileChooser({
  chatId,
  pageId,
  chooser,
  mine,
  onDone,
}: {
  chatId: string;
  pageId: string;
  chooser: Event<"fileChooser">;
  mine: boolean;
  onDone: () => void;
}) {
  const input = React.useRef<HTMLInputElement>(null);
  const mayGive = usePairedMay("POST /local/engine/v1/browser/sendFiles");
  const [sending, setSending] = React.useState(false);
  const [problem, setProblem] = React.useState<string | null>(null);
  const give = async (files: readonly File[]) => {
    setSending(true);
    setProblem(null);
    try {
      const attachments = await Promise.all(
        files.map(async (file) => ({
          name: file.name,
          mimeType: file.type || "application/octet-stream",
          data: await base64Of(file),
        })),
      );
      await engineCall("browser", "sendFiles", { chatId, pageId, chooserId: chooser.id, attachments });
      onDone();
    } catch (error) {
      setProblem(reasonOf(error));
      setSending(false);
    }
  };
  return (
    <Ask role="dialog" label={msg("agent.browser.page_files")}>
      <input
        ref={input}
        type="file"
        hidden
        multiple={chooser.multiple}
        accept={chooser.accept}
        onChange={(event) => {
          const files = [...(event.target.files ?? [])];
          // The same file can come again after a failure.
          event.target.value = "";
          if (files.length) void give(files);
        }}
      />
      {problem && (
        <p role="alert" className="text-destructive">
          {problem}
        </p>
      )}
      {!mine && <p className="text-muted-foreground">{msg("agent.browser.control_to_answer")}</p>}
      <div className="flex justify-end gap-2">
        <Button variant="outline" size="sm" disabled={!mine || sending || !mayGive} onClick={() => void give([])}>
          {msg("shared.agent.cancel")}
        </Button>
        <Button size="sm" disabled={!mine || sending || !mayGive} onClick={() => input.current?.click()}>
          {msg("agent.browser.page_choose_files")}
        </Button>
      </div>
    </Ask>
  );
}

/** The choices of a list on the page. The picture of a page cannot show them, because the browser draws them itself. */
export function SelectMenu({
  menu,
  page,
  onChoose,
  onClose,
}: {
  menu: Event<"selectMenu">;
  page: { width: number; height: number };
  onChoose: (index: number) => void;
  onClose: () => void;
}) {
  const list = React.useRef<HTMLDivElement>(null);
  const part = (length: number, of: number) => `${(length / of) * 100}%`;
  const below = page.height - menu.y - menu.height;
  const up = below < menu.y;
  React.useEffect(() => {
    const buttons = list.current?.querySelectorAll<HTMLButtonElement>("button:not(:disabled)");
    const chosen = list.current?.querySelector<HTMLButtonElement>('[aria-selected="true"]:not(:disabled)');
    (chosen ?? buttons?.[0])?.focus();
  }, [menu.id]);
  const onKeyDown = (event: React.KeyboardEvent) => {
    if (event.key === "Escape") {
      event.stopPropagation();
      return onClose();
    }
    const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
    if (!step) return;
    event.preventDefault();
    const buttons = [...(list.current?.querySelectorAll<HTMLButtonElement>("button:not(:disabled)") ?? [])];
    const at = buttons.indexOf(document.activeElement as HTMLButtonElement);
    buttons[Math.min(buttons.length - 1, Math.max(0, at + step))]?.focus();
  };
  return (
    <>
      <div aria-hidden className="pointer-events-auto fixed inset-0 z-10" onPointerDown={onClose} />
      <div
        ref={list}
        role="listbox"
        aria-label={msg("agent.browser.page_list")}
        onKeyDown={onKeyDown}
        // The list opens to the side of the field that has more room.
        style={{
          left: part(menu.x, page.width),
          minWidth: part(menu.width, page.width),
          maxHeight: `min(15rem, ${part(up ? menu.y : below, page.height)})`,
          ...(up
            ? { bottom: part(page.height - menu.y, page.height) }
            : { top: part(menu.y + menu.height, page.height) }),
        }}
        className="pointer-events-auto absolute z-10 overflow-auto border border-border bg-popover p-1 text-[13px] text-popover-foreground shadow-lg"
      >
        {menu.options.map((option, index) => (
          <button
            key={index}
            type="button"
            role="option"
            aria-selected={index === menu.selectedIndex}
            disabled={option.disabled}
            onClick={() => onChoose(index)}
            className={cn(
              "block w-full truncate px-2 py-1.5 text-start outline-none hover:bg-accent focus-visible:bg-accent disabled:opacity-50",
              index === menu.selectedIndex && "font-medium text-primary",
            )}
          >
            <bdi>{option.label}</bdi>
          </button>
        ))}
      </div>
    </>
  );
}

const ROW = "flex shrink-0 items-center gap-2 border-t border-border px-3 py-1.5 text-[13px]";

/** A file that the page gave. It is on the computer of the engine until the user saves it here. */
export function DownloadRow({
  chatId,
  pageId,
  download,
  onDone,
}: {
  chatId: string;
  pageId: string;
  download: Event<"download">;
  onDone: () => void;
}) {
  const [saving, setSaving] = React.useState(false);
  const [problem, setProblem] = React.useState<string | null>(null);
  const save = async () => {
    setSaving(true);
    setProblem(null);
    try {
      const file = await engineCall<MediaFile>("browser", "readDownload", chatId, pageId, download.id);
      const bytes = Uint8Array.from(atob(file.base64), (letter) => letter.charCodeAt(0));
      // The type stays general, so that no page of the download opens inside the app.
      saveFile(new Blob([bytes], { type: "application/octet-stream" }), download.fileName);
      onDone();
    } catch (error) {
      setProblem(reasonOf(error));
      setSaving(false);
    }
  };
  return (
    <div role="status" className={ROW}>
      <span className="min-w-0 flex-1 truncate">
        {problem ? (
          <span className="text-destructive">{problem}</span>
        ) : (
          formatMsg("agent.browser.page_download", { name: download.fileName, size: formatBytes(download.sizeBytes) })
        )}
      </span>
      <Button variant="outline" size="xs" disabled={saving} onClick={() => void save()}>
        {msg("agent.browser.page_save")}
      </Button>
      <TooltipButton tooltip={msg("agent.browser.page_dismiss")}>
        <Button variant="ghost" size="icon-xs" aria-label={msg("agent.browser.page_dismiss")} onClick={onDone}>
          <X className="size-3.5" aria-hidden />
        </Button>
      </TooltipButton>
    </div>
  );
}

/** The page copied a text, and the browser lets this window write it only after a click. */
export function CopiedRow({ text, onDone }: { text: string; onDone: () => void }) {
  const [failed, setFailed] = React.useState(false);
  const copy = () => {
    const written = navigator.clipboard?.writeText(text) ?? Promise.reject(new Error("No clipboard."));
    void written.then(onDone, () => setFailed(true));
  };
  return (
    <div role="status" className={ROW}>
      <span className={cn("min-w-0 flex-1 truncate", failed && "text-destructive")}>
        {msg(failed ? "agent.browser.page_copy_failed" : "agent.browser.page_copied")}
      </span>
      <Button variant="outline" size="xs" onClick={copy}>
        {msg("agent.browser.page_copy")}
      </Button>
      <TooltipButton tooltip={msg("agent.browser.page_dismiss")}>
        <Button variant="ghost" size="icon-xs" aria-label={msg("agent.browser.page_dismiss")} onClick={onDone}>
          <X className="size-3.5" aria-hidden />
        </Button>
      </TooltipButton>
    </div>
  );
}
