"use client";

import * as React from "react";
import { Dialog as DialogPrimitive } from "radix-ui";

import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { IconSwap } from "@/shared/ui/icon-swap";
import { ownClipboard, type FileTarget } from "@/shared/ui/agent/file-actions";
import { FileLinkContext, type FileLinks } from "@/shared/ui/agent/markdown-media";
import { CopyGlyph, useCopyToClipboard } from "@/shared/ui/copy-button";
import {
  CaretRight,
  Code,
  DotsThree,
  Eye,
  SidebarSimple,
  TextAlignLeft,
  X,
} from "@/shared/ui/icons";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import { DropdownMenu } from "@/shared/ui/primitives/dropdown-menu";

import { CodeAppearanceStyle } from "./code-style";
import { CodeEditor } from "./editor";
import { FileActionRows, FileBody, isMarkdown, MenuButton, ToolButton } from "./file-view";
import type { RepoFile } from "./lib";
import { PaneMenuContent } from "./menu-look";
import { FileGlyph } from "./parts";

const noEdit = () => {};

/** The file that the dialog shows. A new object opens it, or moves it to another file. */
export interface OpenedFile {
  /** Its path from the project root, or as written when it is outside. */
  path: string;
  line: number | null;
  inside: boolean;
}

/**
 * A project file over the app, read-only, so the side panel stays as it is.
 *
 * Args:
 *   shown: The file to show, or null while closed.
 *   file: Its content and state; null for a path that is not in the project.
 *   treeFailed: The project's files did not load, so a null `file` can still be in the project.
 *   target: The file behind the path, for its actions.
 *   links: Opens the links of rendered Markdown in this dialog.
 *   onOpenInPanel: Moves the file to a panel tab; null when the panel cannot show it.
 *   onClose: Closes the dialog.
 */
export function FileDialog({
  shown,
  file,
  treeFailed,
  target,
  links,
  onOpenInPanel,
  onClose,
}: {
  shown: OpenedFile | null;
  file: RepoFile | null;
  treeFailed: boolean;
  target: FileTarget | null;
  links: FileLinks;
  onOpenInPanel: (() => void) | null;
  onClose: () => void;
}) {
  // The dialog has no trigger of its own, so Radix does not know the link to give focus back to.
  const opener = React.useRef<HTMLElement | null>(null);
  return (
    <Dialog open={shown !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent
        showCloseButton={false}
        aria-describedby={undefined}
        className={cn(
          "flex h-[85dvh] flex-col gap-0 overflow-hidden bg-card p-0 sm:max-w-[min(72rem,92vw)]",
          "max-sm:h-dvh max-sm:max-h-none max-sm:max-w-none max-sm:rounded-none max-sm:border-0",
        )}
        onOpenAutoFocus={(e) => {
          opener.current = document.activeElement as HTMLElement | null;
          // A focused button opens its tooltip, which would then catch the first Escape.
          e.preventDefault();
          (e.currentTarget as HTMLElement).focus();
        }}
        onCloseAutoFocus={(e) => {
          e.preventDefault();
          if (opener.current?.isConnected) opener.current.focus();
        }}
      >
        {shown && target && (
          <FileCard
            // A new file starts with its own view and scroll place.
            key={`${shown.path}:${shown.line}`}
            shown={shown}
            file={file}
            treeFailed={treeFailed}
            target={target}
            links={links}
            onOpenInPanel={onOpenInPanel}
          />
        )}
      </DialogContent>
    </Dialog>
  );
}

function FileCard({
  shown,
  file,
  treeFailed,
  target,
  links,
  onOpenInPanel,
}: {
  shown: OpenedFile;
  file: RepoFile | null;
  treeFailed: boolean;
  target: FileTarget;
  links: FileLinks;
  onOpenInPanel: (() => void) | null;
}) {
  const [wrap, setWrap] = React.useState(true);
  // A link to a line shows the source: rendered Markdown has no lines.
  const [rich, setRich] = React.useState(shown.line === null);
  const { copied, copy } = useCopyToClipboard();
  const markdown = isMarkdown(shown.path);
  const readable = !!file && !file.loading && !file.issue;
  const mark = React.useMemo(
    () => (shown.line === null ? null : { line: shown.line }),
    [shown.line],
  );
  const parts = shown.path.split("/").filter(Boolean);
  return (
    <>
      <CodeAppearanceStyle />
      <header className="flex h-11 shrink-0 items-center gap-2 border-b border-border/70 ps-3 pe-2">
        <FileGlyph path={shown.path} />
        <DialogPrimitive.Title
          dir="ltr"
          title={shown.path}
          className="flex min-w-0 flex-1 items-center gap-0.5 text-[12.5px] font-normal"
        >
          {/* A screen reader hears one path, not a list of parts. */}
          <span className="sr-only">{shown.path}</span>
          {parts.map((part, i) => {
            const last = i === parts.length - 1;
            return (
              <React.Fragment key={i}>
                <span
                  aria-hidden
                  className={cn(
                    "truncate",
                    last
                      ? "min-w-0 shrink-[1] font-medium text-foreground"
                      : "min-w-0 shrink-[4] text-muted-foreground",
                  )}
                >
                  {part}
                </span>
                {!last && (
                  <CaretRight aria-hidden className="size-3 shrink-0 text-muted-foreground" />
                )}
              </React.Fragment>
            );
          })}
        </DialogPrimitive.Title>
        <span className="flex shrink-0 items-center gap-0.5">
          {readable && markdown && (
            <ToolButton
              label={msg("submit.agentic_ide.review.rich_preview")}
              pressed={rich}
              onClick={() => setRich((r) => !r)}
            >
              <IconSwap id={rich ? "eye" : "code"}>
                {rich ? <Eye className="size-4" /> : <Code className="size-4" />}
              </IconSwap>
            </ToolButton>
          )}
          {readable && !(markdown && rich) && (
            <ToolButton
              label={msg("submit.agentic_ide.review.word_wrap")}
              pressed={wrap}
              onClick={() => setWrap((w) => !w)}
            >
              <TextAlignLeft className="size-4" />
            </ToolButton>
          )}
          {readable && (
            <ToolButton
              label={msg("shared.file.copy_text")}
              onClick={() => void ownClipboard(async () => void (await copy(file.after)))}
            >
              <CopyGlyph copied={copied} />
            </ToolButton>
          )}
          <DropdownMenu>
            <MenuButton label={msg("submit.agentic_ide.review.file_controls")}>
              <DotsThree className="size-4" weight="bold" />
            </MenuButton>
            <PaneMenuContent align="end" className="min-w-52">
              <FileActionRows target={{ ...target, line: shown.line ?? undefined }} />
            </PaneMenuContent>
          </DropdownMenu>
          {onOpenInPanel && (
            <ToolButton label={msg("shared.file.open_in_panel")} onClick={onOpenInPanel}>
              <SidebarSimple className="size-4 -scale-x-100 rtl:scale-x-100" />
            </ToolButton>
          )}
          <DialogPrimitive.Close asChild>
            <button
              type="button"
              aria-label={msg("shared.dialog.close")}
              className="flex size-7 items-center justify-center rounded-soft text-muted-foreground transition-colors duration-150 hover:bg-accent hover:text-foreground"
            >
              <X className="size-4" />
            </button>
          </DialogPrimitive.Close>
        </span>
      </header>
      <div className="ide-scroll min-h-0 flex-1 overflow-auto">
        {file ? (
          <FileLinkContext.Provider value={links}>
            <div
              className={cn(
                "h-full",
                readable && markdown && rich && "mx-auto h-auto max-w-[80ch]",
              )}
            >
              <FileBody file={file} target={target} rich={rich}>
                <CodeEditor
                  path={file.path}
                  base=""
                  value={file.after}
                  readOnly
                  onChange={noEdit}
                  review={false}
                  wrap={wrap}
                  mark={mark}
                />
              </FileBody>
            </div>
          </FileLinkContext.Provider>
        ) : (
          <p className="p-6 text-[13px] text-muted-foreground">
            {msg(treeFailed ? "shared.file.tree_failed" : "shared.file.outside")}
          </p>
        )}
      </div>
    </>
  );
}
