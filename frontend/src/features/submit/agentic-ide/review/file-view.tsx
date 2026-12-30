/** The parts that the pane's file tab and the file dialog share. */

import * as React from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import { FILE_BYTES_MAX, FileReadError } from "@/shared/lib/file-source";
import { cn } from "@/shared/lib/utils";
import { useWait, type Wait } from "@/shared/hooks/use-wait";
import { drawnType, fetchFile, FileMenuRows, type FileTarget } from "@/shared/ui/agent/file-actions";
import { MessageMarkdown } from "@/shared/ui/agent/message-markdown";
import { DropdownMenuItem, DropdownMenuTrigger } from "@/shared/ui/primitives/dropdown-menu";
import { LoadingState } from "@/shared/ui/loading-state";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Bone, Skeleton } from "@/shared/ui/skeleton";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { WaitProgress } from "@/shared/ui/wait-progress";

import type { RepoFile } from "./lib";
import { MENU_ROW, MiniSwitch } from "./menu-look";

const iconButton =
  "flex size-7 items-center justify-center rounded-soft text-muted-foreground transition-colors duration-150 hover:bg-accent hover:text-foreground data-[state=open]:bg-accent data-[state=open]:text-foreground";

/**
 * An icon button with a tooltip. `pressed` is a
 * toggle with a fixed label; `active` only marks a button whose label already
 * says its state.
 */
export function ToolButton({
  label,
  pressed,
  active,
  disabled,
  onClick,
  children,
}: {
  label: string;
  pressed?: boolean;
  active?: boolean;
  disabled?: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <TooltipButton tooltip={label}>
      <button
        type="button"
        aria-label={label}
        aria-pressed={pressed}
        disabled={disabled}
        onClick={onClick}
        className={cn(
          iconButton,
          (pressed || active) && "bg-accent text-foreground",
          "disabled:pointer-events-none disabled:opacity-40",
        )}
      >
        {children}
      </button>
    </TooltipButton>
  );
}

/** A menu trigger with a tooltip; Radix needs the trigger inside the tooltip. */
export function MenuButton({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <TooltipButton tooltip={label}>
      <DropdownMenuTrigger asChild>
        <button type="button" aria-label={label} className={iconButton}>
          {children}
        </button>
      </DropdownMenuTrigger>
    </TooltipButton>
  );
}

/** A menu row with an icon at the start and, for a setting, a switch at the end. */
export function MenuRow({
  icon,
  label,
  checked,
  keepOpen,
  disabled,
  onSelect,
}: {
  icon?: React.ReactNode;
  label: string;
  checked?: boolean;
  keepOpen?: boolean;
  disabled?: boolean;
  onSelect: () => void;
}) {
  return (
    <DropdownMenuItem
      disabled={disabled}
      onSelect={(e) => {
        // Settings stay open, so the reader can flip several in a row.
        if (keepOpen) e.preventDefault();
        onSelect();
      }}
      role={checked === undefined ? "menuitem" : "menuitemcheckbox"}
      aria-checked={checked}
      className={MENU_ROW}
    >
      <span className="flex size-4 shrink-0 items-center justify-center text-muted-foreground [&>svg]:size-4">
        {icon}
      </span>
      <span className="min-w-0 flex-1 truncate">{label}</span>
      {checked !== undefined && <MiniSwitch on={checked} />}
    </DropdownMenuItem>
  );
}

/** The file's own actions as menu rows: open, show in Finder, download and copy. */
export function FileActionRows({ target }: { target: FileTarget }) {
  return (
    <FileMenuRows
      target={target}
      menu="dropdown"
      className={MENU_ROW}
      row={(action) => (
        <MenuRow
          key={action.id}
          icon={action.icon}
          label={action.label}
          disabled={action.disabled}
          onSelect={action.run}
        />
      )}
    />
  );
}

/** A Markdown file as the reader will see it, for "Rich preview". */
export function RichPreview({ file }: { file: RepoFile }) {
  return (
    <div className="border-s-[3px] border-[var(--success)] px-6 py-4 text-[13.5px]">
      <MessageMarkdown content={file.after} />
    </div>
  );
}

export const isMarkdown = (path: string) => /\.mdx?$/i.test(path);

function Notice({ children }: { children: React.ReactNode }) {
  return <p className="p-6 text-[13px] text-muted-foreground">{children}</p>;
}

// 0 is a blank line.
const CODE_LINE_WIDTHS = [38, 52, 0, 30, 64, 57, 44, 18, 0, 35, 60, 48];

function LoadingNotice({ wait }: { wait: Wait | null }) {
  const label = msg("submit.agentic_ide.loading_file");
  return (
    <div className="relative">
      <SkeletonStatus label={label} className="py-2">
        {/* The editor's lines and number gutter; code reads left to right in every language. */}
        <div dir="ltr" className="text-[12.5px] leading-[1.6]">
          {CODE_LINE_WIDTHS.map((width, line) => (
            <div key={line} className="flex h-[1.6em] items-center pe-6">
              <Bone className="ms-4 me-4.5 h-2.5 w-3.5 shrink-0" />
              {width > 0 && (
                <Skeleton
                  width={`${width}%`}
                  height={10}
                  containerClassName="flex-1 leading-none"
                />
              )}
            </div>
          ))}
        </div>
      </SkeletonStatus>
      <WaitProgress floating wait={wait} label={label} />
    </div>
  );
}

/** A file the repository cannot give as text, or one still on its way, with its progress. */
export function FileNotice({ file, wait = null }: { file: RepoFile; wait?: Wait | null }) {
  // An image or a PDF has no code lines: it waits as its own view does.
  const type = drawnType(file.path);
  if (file.loading)
    return type ? <DrawnLoading type={type} wait={wait} /> : <LoadingNotice wait={wait} />;
  if (!file.issue) return null;
  return <Notice>{msg(`submit.agentic_ide.review.issue.${file.issue}`)}</Notice>;
}

function DrawnLoading({ type, wait }: { type: string; wait: Wait | null }) {
  const label = msg("submit.agentic_ide.loading_file");
  return (
    <div className="flex min-h-full flex-col items-center justify-center px-4">
      <LoadingState
        wait={wait}
        srLabel={label}
        skeleton={
          <Bone
            className={cn(
              "mx-auto my-4 w-full",
              type === "application/pdf" ? "aspect-[210/297] max-w-xl" : "aspect-[4/3] max-w-lg",
            )}
          />
        }
      />
      <WaitProgress wait={wait} label={label} />
    </div>
  );
}

/** An image or a PDF, drawn from the file's bytes. */
function DrawnFile({ target, type }: { target: FileTarget; type: string }) {
  const [shown, setShown] = React.useState<{ url: string } | { issue: string } | null>(null);
  const source = target.source;
  const sourceKey = JSON.stringify(source);
  const wait = useWait({
    key: "repo-file-bytes",
    active: !shown,
    subject: target.path,
    failed: shown !== null && "issue" in shown,
  });
  React.useEffect(() => {
    if (!source) return;
    const stop = new AbortController();
    let url: string | null = null;
    setShown(null);
    fetchFile(source, target.path, stop.signal).then(
      (bytes) => {
        if (stop.signal.aborted) return;
        // Typed here, so the browser never runs the bytes as a page.
        url = URL.createObjectURL(new Blob([bytes], { type }));
        setShown({ url });
      },
      (err: unknown) => {
        if (stop.signal.aborted) return;
        setShown({
          issue:
            err instanceof FileReadError && err.reason === "too_large"
              ? formatMsg("shared.file.too_large", { limit: FILE_BYTES_MAX / 1024 / 1024 })
              : msg("submit.agentic_ide.review.issue.unreadable"),
        });
      },
    );
    return () => {
      stop.abort();
      if (url) URL.revokeObjectURL(url);
    };
    // The key stands for the source: a new object for the same place reads nothing again.
  }, [sourceKey, target.path, type]);
  if (!shown) return <DrawnLoading type={type} wait={wait} />;
  if ("issue" in shown) return <Notice>{shown.issue}</Notice>;
  if (type === "application/pdf")
    // Chrome's PDF viewer does not load in a sandboxed frame; the blob is typed as a PDF only.
    return (
      <iframe src={shown.url} title={target.path} className="h-full w-full border-0 bg-white" />
    );
  return (
    <div className="flex min-h-full items-center justify-center p-6">
      <img
        src={shown.url}
        alt={target.path}
        className="max-w-full object-contain"
        onError={() => setShown({ issue: msg("submit.agentic_ide.review.issue.unreadable") })}
      />
    </div>
  );
}

/**
 * One file's content: a notice, a drawn image or PDF, rendered Markdown, or the editor.
 *
 * Args:
 *   file: The file and its state.
 *   target: Where its bytes are, or null when only text can show.
 *   rich: Show Markdown rendered.
 *   children: The editor, for a file that shows as text.
 */
export function FileBody({
  file,
  target,
  rich,
  children,
}: {
  file: RepoFile;
  target: FileTarget | null;
  rich: boolean;
  children: React.ReactNode;
}) {
  const type = drawnType(file.path);
  const wait = useWait({
    key: "repo-file-text",
    active: !!file.loading,
    subject: file.path,
    failed: file.issue === "unreadable",
  });
  if (
    target?.source &&
    !file.loading &&
    (file.issue === "binary" || file.issue === "too_large") &&
    type &&
    // A browser that downloads PDFs instead of showing them gets the notice.
    (type !== "application/pdf" || navigator.pdfViewerEnabled !== false)
  )
    return <DrawnFile target={target} type={type} />;
  if (file.loading || file.issue) return <FileNotice file={file} wait={wait} />;
  if (rich && isMarkdown(file.path) && file.after !== "") return <RichPreview file={file} />;
  return children;
}
