"use client";

import * as React from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { Button } from "@/shared/ui/primitives/button";
import { ContextMenu, ContextMenuContent, ContextMenuTrigger } from "@/shared/ui/primitives/context-menu";
import { PANE_ROW_CLASS } from "@/shared/ui/list-row";
import { RemovableRow, RowList } from "@/shared/ui/list-motion";

import { openArtifact } from "../hooks/use-artifacts";
import {
  deleteArtifact,
  deleteLibraryEntry,
  openLibraryEntry,
  renameArtifact,
  renameLibraryEntry,
} from "../lib/api";
import type { ArtifactKind, ArtifactSummary, LibraryEntry } from "../lib/types";
import {
  artifactInfo,
  libraryErrorText,
  renameTitle,
  saveForShare,
  useArtifactActions,
} from "./ArtifactActions";
import { kindLabel, titleDir } from "./ArtifactHeader";

// Its importers keep this path; the actions module owns it to avoid an import cycle.
export { libraryErrorText };

// The whole box opens the artifact: no Open button, a hover tint shows it is a target.
// The end padding keeps the title clear of the action buttons, which are 44px wide on touch.
const ROW_BUTTON_CLASS = cn(
  "flex w-full flex-col justify-center gap-1.5 pe-36 any-pointer-coarse:pe-[calc(4*44px+1.25rem)] text-start transition-colors hover:bg-muted/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50 disabled:cursor-default disabled:hover:bg-transparent",
  PANE_ROW_CLASS,
);

// The actions show on hover or keyboard focus, so the list stays quiet.
const ROW_ACTIONS_CLASS =
  "absolute end-2 top-1/2 flex -translate-y-1/2 items-center gap-0.5 opacity-0 transition-opacity group-hover:opacity-100 focus-within:opacity-100 has-[[data-state=open]]:opacity-100";

/** One row: the box opens the item, the actions sit at its end, and a right-click opens the same actions. */
function Row({
  actions,
  children,
  ...box
}: {
  actions: ReturnType<typeof useArtifactActions>;
  children: React.ReactNode;
} & React.ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <div className="group relative">
      <ContextMenu>
        <ContextMenuTrigger asChild>
          <button type="button" className={ROW_BUTTON_CLASS} {...box}>
            {children}
          </button>
        </ContextMenuTrigger>
        <ContextMenuContent className="min-w-44">{actions.menu}</ContextMenuContent>
      </ContextMenu>
      <div className={ROW_ACTIONS_CLASS}>{actions.buttons}</div>
      {actions.dialogs}
    </div>
  );
}

function RowTitle({ title, kind }: { title: string; kind: ArtifactKind }) {
  return (
    <div className="flex w-full min-w-0 items-baseline gap-2">
      <span dir={titleDir(title)} className="truncate text-sm font-medium text-foreground">
        {title}
      </span>
      {kindLabel(kind) && (
        <span dir="auto" className="shrink-0 text-xs text-muted-foreground">
          {kindLabel(kind)}
        </span>
      )}
    </div>
  );
}

function EntryRow({
  entry,
  conversationId,
}: {
  entry: LibraryEntry;
  conversationId: string | null;
}) {
  const [pending, setPending] = React.useState(false);
  const [status, setStatus] = React.useState<string | null>(null);
  // Only the owner manages the entry; a member's delete removes it from their own library.
  const owner = entry.role === "owner";
  const actions = useArtifactActions({
    title: entry.title,
    info: artifactInfo({ updatedAt: entry.updated_at, sharedBy: entry.shared_by }),
    rename: owner ? (title) => renameTitle(entry.id, title, renameLibraryEntry) : undefined,
    share: owner ? async () => entry.id : undefined,
    remove: () => deleteLibraryEntry(entry.id),
    removeMode: owner ? "delete" : "leave",
    deleteDescription: msg(
      owner ? "artifacts.library.delete_description" : "artifacts.library.leave_description",
    ),
  });
  const open = async () => {
    if (!conversationId) return;
    setPending(true);
    setStatus(null);
    try {
      const opened = await openLibraryEntry(entry.id, conversationId);
      if (opened.result === "columns_do_not_fit" || !opened.artifact) {
        setStatus(
          formatMsg("artifacts.library.columns_missing", {
            columns: opened.missing_columns.join(", "),
          }),
        );
        return;
      }
      openArtifact({ id: opened.artifact.id, title: opened.artifact.title, kind: opened.artifact.kind });
    } catch (error) {
      setStatus(libraryErrorText(error));
    } finally {
      setPending(false);
    }
  };
  return (
    <RemovableRow data-entry={entry.id} className="flex flex-col gap-1.5">
      <Row actions={actions} disabled={pending || !conversationId} onClick={() => void open()}>
        <RowTitle title={entry.title} kind={entry.kind} />
      </Row>
      {status && (
        <p role="status" className="text-xs text-destructive">
          {status}
        </p>
      )}
    </RemovableRow>
  );
}

/** One artifact of the workspace. A click on its box shows this same artifact in the pane, not a copy. */
function ArtifactRow({ artifact }: { artifact: ArtifactSummary }) {
  const title = artifact.title || msg("artifacts.untitled");
  const actions = useArtifactActions({
    title,
    info: artifactInfo({
      updatedAt: artifact.updated_at,
      chat: artifact.conversation_id
        ? artifact.conversation_title ||
          msg("auto.features.agent.panel.components.conversationdrawer.untitled")
        : null,
    }),
    rename: (next) => renameTitle(artifact.id, next, renameArtifact),
    share: () => saveForShare(artifact.id),
    remove: () => deleteArtifact(artifact.id),
    deleteDescription: msg("artifacts.delete_description"),
  });
  return (
    <RemovableRow data-artifact={artifact.id}>
      <Row
        actions={actions}
        onClick={() => openArtifact({ id: artifact.id, title: artifact.title, kind: artifact.kind })}
      >
        <RowTitle title={title} kind={artifact.kind} />
      </Row>
    </RemovableRow>
  );
}

/**
 * The pane's Artifacts tab: the artifacts of every chat in the workspace, then
 * the user's saved UIs (SKY-1057), with no headings or empty-state text. An artifact opens as itself, so any chat can
 * change it. A click on a saved UI's box makes a new artifact of this chat from the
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
  /** The chat an open adds the artifact to; null disables the boxes. */
  conversationId: string | null;
  /** The received shares, above the list. */
  notices?: React.ReactNode;
}) {
  return (
    <div className="flex h-full min-h-0 flex-col gap-3 overflow-y-auto p-3">
      {notices}
      {artifacts.length > 0 && (
        <RowList aria-label={msg("artifacts.library.workspace_label")} className="space-y-2">
          {artifacts.map((artifact) => (
            <ArtifactRow key={artifact.id} artifact={artifact} />
          ))}
        </RowList>
      )}
      {entries.length > 0 && (
        <RowList aria-label={msg("artifacts.library.label")} className="space-y-2">
          {entries.map((entry) => (
            <EntryRow key={entry.id} entry={entry} conversationId={conversationId} />
          ))}
        </RowList>
      )}
    </div>
  );
}
