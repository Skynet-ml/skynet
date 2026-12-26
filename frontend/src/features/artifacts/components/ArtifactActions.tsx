"use client";

import * as React from "react";

import { toast } from "react-toastify";

import { formatRelativeTime } from "@/shared/lib/formatters";
import { artifactEdits } from "@/shared/lib/list-edits";
import { formatMsg, msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { ChatText, Clock, Info, PencilSimple, ShareNetwork, Trash, User } from "@/shared/ui/icons";
import { InfoRows, type InfoRow } from "@/shared/ui/info-rows";
import { Button } from "@/shared/ui/primitives/button";
import { ContextMenuItem, ContextMenuSeparator } from "@/shared/ui/primitives/context-menu";
import { Input } from "@/shared/ui/primitives/input";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import { TooltipButton } from "@/shared/ui/tooltip-button";

import { announceLibraryChange } from "../hooks/use-artifacts";
import { ArtifactApiError, saveToLibrary } from "../lib/api";
import { ArtifactShareDialog } from "./ArtifactShareDialog";

/** The message for a failed library or share request; `failed` names the action when the server gives no reason. */
export function libraryErrorText(error: unknown, failed = msg("artifacts.library.failed")): string {
  if (error instanceof ArtifactApiError && error.code === "rate_limit.exceeded")
    return formatMsg("artifacts.share.rate_limited", {
      seconds: Number(error.params?.retry_after ?? 60),
    });
  if (error instanceof ArtifactApiError && error.status === 404)
    return msg("artifacts.library.gone");
  return failed;
}

/**
 * The facts of an artifact or saved UI for its info icon.
 *
 * Args:
 *   updatedAt: When it last changed.
 *   chat: The chat title; null when the chat is deleted, undefined to leave the row out.
 *   sharedBy: Who shared a saved UI with the caller.
 *
 * Returns:
 *   The info rows.
 */
export function artifactInfo({
  updatedAt,
  chat,
  sharedBy,
}: {
  updatedAt: string;
  chat?: string | null;
  sharedBy?: string | null;
}): InfoRow[] {
  const rows: InfoRow[] = [
    { icon: Clock, label: msg("artifacts.info.changed"), value: formatRelativeTime(updatedAt) },
  ];
  if (chat !== undefined)
    rows.push({
      icon: ChatText,
      label: msg("artifacts.info.chat"),
      value: chat ?? msg("artifacts.info.chat_deleted"),
      dir: "auto",
      truncate: true,
    });
  if (sharedBy)
    rows.push({ icon: User, label: msg("artifacts.info.shared_by"), value: sharedBy, dir: "ltr" });
  return rows;
}

const ICON_BUTTON_CLASS = "text-muted-foreground hover:text-foreground";

/** The app's info icon: a quiet `i` button whose tooltip lists the facts. */
function InfoTip({ rows }: { rows: readonly InfoRow[] }) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button variant="plain" size="icon-sm" aria-label={msg("artifacts.info.label")}>
          <Info className="size-4" aria-hidden="true" />
        </Button>
      </TooltipTrigger>
      <TooltipContent
        side="top"
        dir={getActiveDir()}
        className="max-w-(--radix-tooltip-content-available-width) text-start"
      >
        <InfoRows rows={rows} />
      </TooltipContent>
    </Tooltip>
  );
}

/**
 * Share one artifact. The shared object is the library entry, so an artifact
 * that is not an entry yet is saved to the library first. The Mac app cannot
 * share, so there the dialog opens on its hosted-account notice and nothing is saved.
 *
 * Args:
 *   entry: Returns the entry id to share; it may save the artifact first.
 *
 * Returns:
 *   The share start, its pending state, and the dialog to render.
 */
function useArtifactShare(entry: () => Promise<string | null>) {
  const [entryId, setEntryId] = React.useState<string | null>(null);
  const [open, setOpen] = React.useState(false);
  const [pending, setPending] = React.useState(false);
  const share = async () => {
    if (isLocalMode()) {
      setEntryId("");
      setOpen(true);
      return;
    }
    setPending(true);
    try {
      const id = await entry();
      if (id === null) return;
      setEntryId(id);
      setOpen(true);
    } catch (error) {
      toast.error(libraryErrorText(error));
    } finally {
      setPending(false);
    }
  };
  const dialog =
    entryId !== null ? (
      <ArtifactShareDialog entryId={entryId} open={open} onOpenChange={setOpen} hideTrigger />
    ) : null;
  return { share: () => void share(), pending, dialog };
}

/**
 * Save an artifact to the library and return its entry id, or null with a
 * toast when the library is full.
 *
 * Args:
 *   artifactId: The artifact.
 *
 * Returns:
 *   The entry id, or null.
 */
export async function saveForShare(artifactId: string): Promise<string | null> {
  const saved = await saveToLibrary(artifactId);
  if (saved.result === "library_full" || !saved.entry) {
    toast.error(formatMsg("artifacts.library.full", { limit: saved.limit }));
    return null;
  }
  announceLibraryChange();
  return saved.entry.id;
}

/**
 * Rename an artifact or a saved UI. Every place that names it shows the new
 * title at once; a failed save puts the old one back and rejects.
 *
 * Args:
 *   id: The artifact or the library entry.
 *   title: The new title.
 *   save: Sends the title and returns the saved row.
 */
export function renameTitle(
  id: string,
  title: string,
  save: (id: string, title: string) => Promise<{ title: string; updated_at: string }>,
): Promise<void> {
  return artifactEdits.change([id], { title }, async () => {
    const saved = await save(id, title);
    return { patch: { title: saved.title, updated_at: saved.updated_at } };
  });
}

export interface ArtifactActionTarget {
  title: string;
  info: readonly InfoRow[];
  /** Rename it; absent hides Rename. */
  rename?: (title: string) => Promise<unknown>;
  /** Share it, given the entry id to share; absent hides Share. */
  share?: () => Promise<string | null>;
  remove: () => Promise<unknown>;
  /** "leave" removes a shared entry only from the caller's library. */
  removeMode?: "delete" | "leave";
  /** The delete dialog's text. */
  deleteDescription: string;
}

/**
 * The info icon and the Rename, Share and Delete actions of one artifact or
 * saved UI. The library rows and the open artifact's header use the same set.
 *
 * Args:
 *   target: What the actions act on.
 *
 * Returns:
 *   The icon buttons, the matching right-click menu items, and the dialogs to render once.
 */
export function useArtifactActions(target: ArtifactActionTarget) {
  const { title, rename, remove } = target;
  const [renaming, setRenaming] = React.useState(false);
  const [name, setName] = React.useState(title);
  const [deleting, setDeleting] = React.useState(false);
  const [pending, setPending] = React.useState(false);
  const shareFlow = useArtifactShare(target.share ?? (async () => null));
  const leave = target.removeMode === "leave";
  const run = async (work: () => Promise<unknown>, close: () => void) => {
    setPending(true);
    try {
      await work();
      close();
      announceLibraryChange();
    } catch (error) {
      toast.error(libraryErrorText(error));
    } finally {
      setPending(false);
    }
  };
  // The typed title of the newest rename, if it failed, so the next try starts from it.
  const failedName = React.useRef<string | null>(null);
  const newestRename = React.useRef(0);
  const startRename = () => {
    setName(failedName.current ?? title);
    failedName.current = null;
    setRenaming(true);
  };
  const saveName = async (next: string) => {
    if (!rename || !renaming) return;
    setRenaming(false);
    failedName.current = null;
    const own = ++newestRename.current;
    try {
      await rename(next);
      announceLibraryChange();
    } catch (error) {
      if (own === newestRename.current) failedName.current = next;
      // The dialog is closed, so the message names the action.
      toast.error(libraryErrorText(error, msg("sidebar.rename.failed")));
    }
  };
  const renameLabel = formatMsg("artifacts.library.rename", { title });
  const removeLabel = formatMsg(leave ? "artifacts.library.leave" : "artifacts.library.delete", { title });

  const buttons = (
    <>
      <InfoTip rows={target.info} />
      {rename && (
        <TooltipButton tooltip={msg("artifacts.rename")} side="top">
          <Button variant="ghost" size="icon-sm" aria-label={renameLabel} className={ICON_BUTTON_CLASS} onClick={startRename}>
            <PencilSimple aria-hidden />
          </Button>
        </TooltipButton>
      )}
      {target.share && (
        <TooltipButton tooltip={msg("share.button")} side="top">
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={msg("share.button")}
            className={ICON_BUTTON_CLASS}
            disabled={shareFlow.pending}
            onClick={shareFlow.share}
          >
            <ShareNetwork aria-hidden />
          </Button>
        </TooltipButton>
      )}
      <TooltipButton tooltip={msg(leave ? "artifacts.remove" : "artifacts.delete")} side="top">
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label={removeLabel}
          className="text-muted-foreground hover:text-destructive"
          onClick={() => setDeleting(true)}
        >
          <Trash aria-hidden />
        </Button>
      </TooltipButton>
    </>
  );

  const menu = (
    <>
      {rename && (
        <ContextMenuItem onSelect={startRename}>
          <PencilSimple className="size-4 shrink-0 text-muted-foreground" aria-hidden />
          {renameLabel}
        </ContextMenuItem>
      )}
      {target.share && (
        <ContextMenuItem onSelect={shareFlow.share}>
          <ShareNetwork className="size-4 shrink-0 text-muted-foreground" aria-hidden />
          {msg("share.button")}
        </ContextMenuItem>
      )}
      {(rename || target.share) && <ContextMenuSeparator />}
      <ContextMenuItem
        onSelect={() => setDeleting(true)}
        className="text-destructive data-[highlighted]:bg-destructive/10"
      >
        <Trash className="size-4 shrink-0" aria-hidden />
        {removeLabel}
      </ContextMenuItem>
    </>
  );

  const dialogs = (
    <>
      {rename && (
        <ConfirmDialog
          open={renaming}
          onOpenChange={setRenaming}
          title={renameLabel}
          confirmLabel={msg("artifacts.library.save_confirm")}
          cancelLabel={msg("artifacts.library.cancel")}
          confirmDisabled={!name.trim() || name.trim() === title}
          onConfirm={() => void saveName(name.trim())}
        >
          <Input
            dir="auto"
            autoFocus
            aria-label={msg("artifacts.library.name")}
            value={name}
            maxLength={200}
            onChange={(e) => setName(e.target.value)}
          />
        </ConfirmDialog>
      )}
      <ConfirmDialog
        open={deleting}
        onOpenChange={setDeleting}
        title={formatMsg(leave ? "artifacts.library.leave_title" : "artifacts.library.delete_title", { title })}
        description={target.deleteDescription}
        confirmLabel={msg(leave ? "artifacts.library.leave_confirm" : "artifacts.library.delete_confirm")}
        cancelLabel={msg("artifacts.library.cancel")}
        variant="danger"
        pending={pending}
        onConfirm={() => void run(remove, () => setDeleting(false))}
      />
      {shareFlow.dialog}
    </>
  );

  return { buttons, menu, dialogs };
}
