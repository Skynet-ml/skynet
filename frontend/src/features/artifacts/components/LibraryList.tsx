"use client";

import * as React from "react";

import { formatRelativeTime } from "@/shared/lib/formatters";
import { formatMsg, msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { BookmarkSimple, PencilSimple, Trash } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";

import { announceLibraryChange, openArtifact } from "../hooks/use-artifacts";
import {
  ArtifactApiError,
  deleteLibraryEntry,
  openLibraryEntry,
  renameLibraryEntry,
  saveToLibrary,
} from "../lib/api";
import type { ArtifactKind, ArtifactSummary, LibraryEntry } from "../lib/types";
import { kindLabel, titleDir } from "./ArtifactHeader";

/** The message for a failed library or share request. */
export function libraryErrorText(error: unknown): string {
  if (error instanceof ArtifactApiError && error.code === "rate_limit.exceeded")
    return formatMsg("artifacts.share.rate_limited", { seconds: Number(error.params?.retry_after ?? 60) });
  if (error instanceof ArtifactApiError && error.status === 404) return msg("artifacts.library.gone");
  return msg("artifacts.library.failed");
}

/**
 * The header's "Save to library" control (SKY-1057). It asks for a name and
 * saves the artifact's newest version. A later save of the same artifact adds
 * a version to the same entry.
 */
export function SaveToLibraryButton({ artifactId, title }: { artifactId: string; title: string }) {
  const [open, setOpen] = React.useState(false);
  const [name, setName] = React.useState(title);
  // Only a name the user typed renames an entry that already exists.
  const [touched, setTouched] = React.useState(false);
  const [pending, setPending] = React.useState(false);
  const [status, setStatus] = React.useState<string | null>(null);
  const save = async () => {
    setPending(true);
    setStatus(null);
    try {
      const saved = await saveToLibrary(artifactId, touched ? name.trim() : undefined);
      if (saved.result === "library_full" || !saved.entry) {
        setStatus(formatMsg("artifacts.library.full", { limit: saved.limit }));
        return;
      }
      announceLibraryChange();
      setStatus(formatMsg("artifacts.library.saved", { n: saved.entry.latest_version }));
    } catch (error) {
      setStatus(libraryErrorText(error));
    } finally {
      setPending(false);
    }
  };
  return (
    <>
      <Button
        variant="ghost"
        size="icon-sm"
        aria-label={msg("artifacts.library.save")}
        onClick={() => {
          setName(title);
          setTouched(false);
          setStatus(null);
          setOpen(true);
        }}
      >
        <BookmarkSimple aria-hidden />
      </Button>
      <ConfirmDialog
        open={open}
        onOpenChange={setOpen}
        title={msg("artifacts.library.save")}
        description={msg("artifacts.library.save_description")}
        confirmLabel={msg("artifacts.library.save_confirm")}
        cancelLabel={msg("artifacts.library.close")}
        onConfirm={() => void save()}
        pending={pending}
        confirmDisabled={!name.trim()}
      >
        <Input
          dir="auto"
          aria-label={msg("artifacts.library.name")}
          value={name}
          maxLength={200}
          onChange={(e) => {
            setName(e.target.value);
            setTouched(true);
          }}
        />
        {status && (
          <p role="status" className="text-sm text-muted-foreground">
            {status}
          </p>
        )}
      </ConfirmDialog>
    </>
  );
}

function EntryRow({ entry, conversationId }: { entry: LibraryEntry; conversationId: string | null }) {
  const [renaming, setRenaming] = React.useState(false);
  const [name, setName] = React.useState(entry.title);
  const [deleting, setDeleting] = React.useState(false);
  const [pending, setPending] = React.useState(false);
  const [status, setStatus] = React.useState<string | null>(null);
  const run = async (work: () => Promise<void>) => {
    setPending(true);
    setStatus(null);
    try {
      await work();
    } catch (error) {
      setStatus(libraryErrorText(error));
    } finally {
      setPending(false);
    }
  };
  const open = () =>
    run(async () => {
      if (!conversationId) return;
      const opened = await openLibraryEntry(entry.id, conversationId);
      if (opened.result === "columns_do_not_fit" || !opened.artifact) {
        setStatus(formatMsg("artifacts.library.columns_missing", { columns: opened.missing_columns.join(", ") }));
        return;
      }
      openArtifact({ id: opened.artifact.id, title: opened.artifact.title, kind: opened.artifact.kind });
    });
  const rename = () =>
    run(async () => {
      await renameLibraryEntry(entry.id, name.trim());
      setRenaming(false);
      announceLibraryChange();
    });
  const remove = () =>
    run(async () => {
      await deleteLibraryEntry(entry.id);
      setDeleting(false);
      announceLibraryChange();
    });
  const kind: ArtifactKind = entry.kind;
  return (
    <li data-entry={entry.id} className="flex flex-col gap-1.5 border-b border-border/60 px-3 py-2.5">
      <div className="flex items-center gap-2">
        {renaming ? (
          <form
            className="flex min-w-0 flex-1 items-center gap-1.5"
            onSubmit={(e) => {
              e.preventDefault();
              if (name.trim()) void rename();
            }}
          >
            <Input
              dir="auto"
              aria-label={msg("artifacts.library.name")}
              value={name}
              maxLength={200}
              onChange={(e) => setName(e.target.value)}
              className="h-7 text-sm"
            />
            <Button type="submit" size="xs" disabled={pending || !name.trim()}>
              {msg("artifacts.library.rename_confirm")}
            </Button>
            <Button type="button" variant="ghost" size="xs" onClick={() => setRenaming(false)}>
              {msg("artifacts.library.cancel")}
            </Button>
          </form>
        ) : (
          <div dir={titleDir(entry.title)} className="flex min-w-0 flex-1 items-baseline gap-2">
            <span className="truncate text-sm font-medium text-foreground">{entry.title}</span>
            <span dir="auto" className="shrink-0 text-xs text-muted-foreground">
              {kindLabel(kind)}
            </span>
          </div>
        )}
        {!renaming && (
          <div className="flex shrink-0 items-center gap-0.5">
            <Button variant="outline" size="xs" disabled={pending || !conversationId} onClick={() => void open()}>
              {msg("artifacts.library.open")}
            </Button>
            <Button
              variant="ghost"
              size="icon-xs"
              aria-label={formatMsg("artifacts.library.rename", { title: entry.title })}
              onClick={() => {
                setName(entry.title);
                setRenaming(true);
              }}
            >
              <PencilSimple aria-hidden />
            </Button>
            <Button
              variant="ghost"
              size="icon-xs"
              aria-label={formatMsg("artifacts.library.delete", { title: entry.title })}
              onClick={() => setDeleting(true)}
            >
              <Trash aria-hidden />
            </Button>
          </div>
        )}
      </div>
      <p className="text-xs text-muted-foreground">
        {formatMsg("artifacts.library.changed", { when: formatRelativeTime(entry.updated_at) })}
        {entry.shared_by && (
          <>
            {" · "}
            <bdi>{formatMsg("artifacts.library.shared_by", { email: entry.shared_by })}</bdi>
          </>
        )}
      </p>
      {status && (
        <p role="status" className="text-xs text-destructive">
          {status}
        </p>
      )}
      <ConfirmDialog
        open={deleting}
        onOpenChange={setDeleting}
        title={formatMsg("artifacts.library.delete_title", { title: entry.title })}
        description={msg("artifacts.library.delete_description")}
        confirmLabel={msg("artifacts.library.delete_confirm")}
        cancelLabel={msg("artifacts.library.cancel")}
        variant="danger"
        pending={pending}
        onConfirm={() => void remove()}
      />
    </li>
  );
}

/** One artifact of the workspace. Open shows this same artifact in the pane, not a copy. */
function ArtifactRow({ artifact }: { artifact: ArtifactSummary }) {
  return (
    <li data-artifact={artifact.id} className="flex flex-col gap-1.5 border-b border-border/60 px-3 py-2.5">
      <div className="flex items-center gap-2">
        <div dir={titleDir(artifact.title)} className="flex min-w-0 flex-1 items-baseline gap-2">
          <span className="truncate text-sm font-medium text-foreground">
            {artifact.title || msg("artifacts.untitled")}
          </span>
          <span dir="auto" className="shrink-0 text-xs text-muted-foreground">
            {kindLabel(artifact.kind)}
          </span>
        </div>
        <Button
          variant="outline"
          size="xs"
          className="shrink-0"
          onClick={() => openArtifact({ id: artifact.id, title: artifact.title, kind: artifact.kind })}
        >
          {msg("artifacts.library.open")}
        </Button>
      </div>
      <p className="truncate text-xs text-muted-foreground">
        {formatMsg("artifacts.library.changed", { when: formatRelativeTime(artifact.updated_at) })}
        {" · "}
        <bdi>
          {artifact.conversation_id
            ? formatMsg("artifacts.library.from_chat", {
                title:
                  artifact.conversation_title ||
                  msg("auto.features.agent.panel.components.conversationdrawer.untitled"),
              })
            : msg("artifacts.library.chat_deleted")}
        </bdi>
      </p>
    </li>
  );
}

const sectionHeading = "px-3 pt-3 pb-1 text-xs font-medium text-muted-foreground";

/**
 * The pane's Artifacts tab: the artifacts of every chat in the workspace, then
 * the user's saved UIs (SKY-1057). An artifact opens as itself, so any chat can
 * change it. A saved UI's Open makes a new artifact of this chat from the
 * entry's newest version; rename and delete change only the library.
 */
export function LibraryList({
  entries,
  artifacts = [],
  conversationId,
  notices,
}: {
  entries: readonly LibraryEntry[];
  /** The artifacts of every chat, the newest change first. */
  artifacts?: readonly ArtifactSummary[];
  /** The chat an open adds the artifact to; null disables Open. */
  conversationId: string | null;
  /** The received shares, above the list. */
  notices?: React.ReactNode;
}) {
  return (
    <div className="flex h-full min-h-0 flex-col overflow-y-auto">
      {notices}
      {artifacts.length > 0 && (
        <>
          <h3 className={sectionHeading}>{msg("artifacts.library.workspace_label")}</h3>
          <ul aria-label={msg("artifacts.library.workspace_label")}>
            {artifacts.map((artifact) => (
              <ArtifactRow key={artifact.id} artifact={artifact} />
            ))}
          </ul>
          <h3 className={sectionHeading}>{msg("artifacts.library.label")}</h3>
        </>
      )}
      {entries.length === 0 ? (
        <p className="p-4 text-sm text-muted-foreground">{msg("artifacts.library.empty")}</p>
      ) : (
        <ul aria-label={msg("artifacts.library.label")}>
          {entries.map((entry) => (
            <EntryRow key={entry.id} entry={entry} conversationId={conversationId} />
          ))}
        </ul>
      )}
    </div>
  );
}
