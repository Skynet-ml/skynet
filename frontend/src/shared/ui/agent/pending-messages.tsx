"use client";

import * as React from "react";
import { Reorder, useDragControls } from "motion/react";
import {
  ArrowBendDownRight,
  DotsSixVertical,
  PencilSimple,
  Trash,
  TreeView,
} from "@/shared/ui/icons";
import { formatMsg, msg } from "@/shared/lib/messages";
import { splitLineComments } from "./line-comments";
import { MediaViewer, useResolvedMedia, type MediaAttachment } from "./media-attachments";
import { splitPastes } from "./pasted-text";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { MovableRow, RemovableRow, RowPresence } from "@/shared/ui/list-motion";
import { cn } from "@/shared/lib/utils";

import type { PendingMessage } from "./steer-queue";

interface PendingMessagesProps {
  sendNowReason?: string;
  paused: boolean;
  /** The chat's model has no plan mode, so a plan message waits until the user sends it. */
  noPlanMode?: boolean;
  /** The running turn takes no files, so a message with files waits for its end. */
  filesWait?: boolean;
  streaming: boolean;
  queued: readonly PendingMessage[];
  steering: readonly PendingMessage[];
  /** Queued follow-ups can go now: into the running turn, or as the next turn after it stops. */
  canPromote: boolean;
  /** The composer can hold the whole message, files too. */
  canEdit: (item: PendingMessage) => boolean;
  onResume: () => void;
  onPromote: (id: string) => void;
  onEdit: (id: string) => void;
  onRemove: (id: string) => void;
  onReorderQueued: (ids: string[]) => void;
  onReorderSteering: (ids: string[]) => void;
  /** What the send button of a row does, when it is not "Steer". */
  promoteLabel?: string;
  /** A change runs, so no other one can start. */
  busy?: boolean;
  /** Images of a message show small in its row and open large. */
  thumbnails?: boolean;
  /** The button that shows the rest of a long queue. */
  fold?: { label: string; expanded: boolean; onToggle: () => void };
}

const iconButtonClass = cn(
  "inline-flex size-7 shrink-0 items-center justify-center rounded-soft text-muted-foreground [@media(pointer:coarse)]:min-h-[44px] [@media(pointer:coarse)]:min-w-[44px]",
  "press hover:bg-accent/60 hover:text-foreground",
  "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
  "disabled:pointer-events-none disabled:opacity-50",
);

function IconAction({
  label,
  className,
  ...props
}: { label: string } & React.ComponentProps<"button">) {
  return (
    <TooltipButton tooltip={label} side="top">
      <button type="button" aria-label={label} className={cn(iconButtonClass, className)} {...props} />
    </TooltipButton>
  );
}

/** The images of a waiting message, which open in the viewer. */
function Thumbnails({ media: given }: { media: readonly MediaAttachment[] }) {
  const media = useResolvedMedia(given);
  const [open, setOpen] = React.useState<number | null>(null);
  const opener = React.useRef<HTMLElement | null>(null);
  return (
    <>
      {media.map((image, at) =>
        image.status === "failed" ? null : (
          <button
            key={image.id}
            type="button"
            aria-label={formatMsg("agent.engine_queue.preview", { name: image.name })}
            className="size-8 shrink-0 overflow-hidden border border-border focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            onClick={(event) => {
              opener.current = event.currentTarget;
              setOpen(at);
            }}
          >
            <img src={image.url} alt="" className="size-full object-cover" />
          </button>
        ),
      )}
      <MediaViewer media={media} index={open} onIndex={setOpen} onClose={() => setOpen(null)} returnFocus={opener} />
    </>
  );
}

const isImage = ({ kind }: MediaAttachment) => kind === "image";

function PendingRow({
  item,
  steering,
  noPlanMode,
  filesWait,
  canPromote,
  canEdit,
  onPromote,
  onEdit,
  onRemove,
  onDragEnd,
  promoteLabel,
  busy,
  thumbnails,
}: {
  item: PendingMessage;
  steering: boolean;
  noPlanMode: boolean;
  filesWait: boolean;
  canPromote: boolean;
  canEdit: (item: PendingMessage) => boolean;
  onPromote: (id: string) => void;
  onEdit: (id: string) => void;
  onRemove: (id: string) => void;
  onDragEnd: () => void;
} & Pick<PendingMessagesProps, "promoteLabel" | "busy" | "thumbnails">) {
  const controls = useDragControls();
  const images = React.useMemo(() => (thumbnails ? (item.extra?.media ?? []).filter(isImage) : []), [thumbnails, item.extra?.media]);
  const preview = previewText(item, images);
  const removeLabel = msg("agent.pending.remove");
  return (
    <MovableRow
      opens
      value={item.id}
      dragListener={false}
      dragControls={controls}
      onDragEnd={onDragEnd}
      className="group relative flex min-h-9 items-center gap-1.5 rounded-[8px] ps-1 pe-1 hover:bg-accent/30 [@media(pointer:coarse)]:min-h-[44px]"
    >
      <TooltipButton tooltip={msg("agent.pending.drag")} side="top">
        <button
          type="button"
          aria-label={msg("agent.pending.drag")}
          onPointerDown={(e) => controls.start(e)}
          className={cn(
            "group/btn [&_svg]:transition-[translate,rotate,scale] [&_svg]:duration-200 [&_svg]:ease-out motion-reduce:[&_svg]:transition-none motion-safe:enabled:hover:[&_svg:not([class*='group-hover/btn']):not([class*='scale-x'])]:scale-110 flex h-7 w-4 shrink-0 cursor-grab touch-none items-center justify-center rounded-md text-muted-foreground transition-colors duration-150 ease-out hover:bg-accent hover:text-foreground motion-reduce:transition-none [@media(pointer:coarse)]:min-h-[44px] [@media(pointer:coarse)]:min-w-[44px]",
            "active:cursor-grabbing",
          )}
        >
          <DotsSixVertical className="size-3.5" />
        </button>
      </TooltipButton>
      {item.uncertain ? (
        <TooltipButton tooltip={msg("agent.pending.uncertain_description")} side="top">
          <button type="button" className="shrink-0 px-1.5 text-xs text-muted-foreground max-[400px]:max-w-16 max-[400px]:truncate">{msg("agent.pending.uncertain")}</button>
        </TooltipButton>
      ) : noPlanMode && item.mode === "plan" && !steering ? (
        <TooltipButton tooltip={msg("agent.pending.no_plan_mode_description")} side="top">
          <button type="button" className="shrink-0 px-1.5 text-xs text-muted-foreground max-[400px]:max-w-16 max-[400px]:truncate">{msg("agent.pending.no_plan_mode")}</button>
        </TooltipButton>
      ) : filesWait && item.extra?.media?.length && !steering ? (
        <TooltipButton tooltip={msg("agent.pending.files_wait_description")} side="top">
          <button type="button" className="shrink-0 px-1.5 text-xs text-muted-foreground max-[400px]:max-w-16 max-[400px]:truncate">{msg("agent.pending.files_wait")}</button>
        </TooltipButton>
      ) : steering ? (
        <TooltipButton tooltip={msg("agent.pending.steering")} side="top">
          <span className="inline-flex shrink-0 text-muted-foreground">
            <ArrowBendDownRight className="size-4 rtl:-scale-x-100" />
          </span>
        </TooltipButton>
      ) : (
        <TooltipButton tooltip={msg("agent.pending.queued")} side="top">
          <span className="inline-flex shrink-0 text-muted-foreground max-[400px]:hidden">
            <TreeView className="size-4 rtl:-scale-x-100" />
          </span>
        </TooltipButton>
      )}
      {images.length > 0 && <Thumbnails media={images} />}
      <p dir="auto" className="min-w-0 flex-1 truncate text-sm" title={preview}>
        {preview}
      </p>
      {!steering && canPromote && !item.uncertain && (
        <IconAction label={promoteLabel ?? msg("agent.pending.steer")} onClick={() => onPromote(item.id)} disabled={busy || item.pulling}>
          <ArrowBendDownRight className="size-4 rtl:-scale-x-100" />
        </IconAction>
      )}
      <IconAction label={msg("agent.pending.edit")} onClick={() => onEdit(item.id)} disabled={busy || item.pulling || !canEdit(item)}>
        <PencilSimple className="size-4" />
      </IconAction>
      <IconAction label={removeLabel} onClick={() => onRemove(item.id)} disabled={busy || item.pulling}>
        <Trash className="size-4" />
      </IconAction>
    </MovableRow>
  );
}

/**
 * One section of the tray, reordered locally while a row is dragged and
 * committed once on drop: reordering steers takes them back from the turn
 * and posts them again, which should not happen at every pixel.
 */
function PendingSection({
  items,
  steering,
  onReorder,
  rowProps,
}: {
  items: readonly PendingMessage[];
  steering: boolean;
  onReorder: (ids: string[]) => void;
  rowProps: Pick<
    React.ComponentProps<typeof PendingRow>,
    | "noPlanMode" | "filesWait" | "canPromote" | "canEdit" | "onPromote" | "onEdit" | "onRemove"
    | "promoteLabel" | "busy" | "thumbnails"
  >;
}) {
  const [dragOrder, setDragOrder] = React.useState<string[] | null>(null);
  const byId = new Map(items.map((item) => [item.id, item]));
  const order =
    dragOrder && dragOrder.length === items.length && dragOrder.every((id) => byId.has(id))
      ? dragOrder
      : items.map((item) => item.id);
  const commit = () => {
    if (dragOrder && order === dragOrder && order.some((id, i) => id !== items[i]?.id)) {
      onReorder(order);
    }
    setDragOrder(null);
  };
  return (
    <Reorder.Group axis="y" values={order} onReorder={setDragOrder} className="flex flex-col">
      <RowPresence>
        {order.map((id) => {
          const item = byId.get(id);
          return item ? (
            <PendingRow key={id} item={item} steering={steering} onDragEnd={commit} {...rowProps} />
          ) : null;
        })}
      </RowPresence>
    </Reorder.Group>
  );
}

/**
 * The tray of messages sent while the agent was still working, attached to
 * the top of the composer: steers the agent will read at its next step, then
 * follow-ups queued to run as their own turns once it is done. Rows can be
 * dragged to reorder, steered, deleted or pulled back for editing.
 */
export function PendingMessages(props: PendingMessagesProps) {
  return (
    <RowPresence>
      {(props.queued.length > 0 || props.steering.length > 0) && <Tray key="tray" {...props} />}
    </RowPresence>
  );
}

function Tray({
  sendNowReason,
  paused,
  noPlanMode = false,
  filesWait = false,
  streaming,
  queued,
  steering,
  canPromote,
  canEdit,
  onResume,
  onPromote,
  onEdit,
  onRemove,
  onReorderQueued,
  onReorderSteering,
  promoteLabel,
  busy,
  thumbnails,
  fold,
}: PendingMessagesProps) {
  const rowProps = { noPlanMode, filesWait, canPromote, canEdit, onPromote, onEdit, onRemove, promoteLabel, busy, thumbnails };
  return (
    <RemovableRow
      as="div"
      opens
      aria-label={msg("agent.pending.list_label")}
      role="group"
      className="mx-3 rounded-t-[12px] border border-b-0 border-border bg-muted/40 p-1"
    >
      {paused && (
        <div className="flex min-w-0 flex-wrap items-center justify-end gap-2 px-2 py-1 text-xs text-muted-foreground">
          <span role="status" className="me-auto">{msg("agent.pending.paused")}</span>
          <button
            type="button"
            onClick={onResume}
            className="shrink-0 px-1.5 text-foreground hover:underline [@media(pointer:coarse)]:min-h-[44px]"
          >
            {msg("agent.pending.resume")}
          </button>
        </div>
      )}
      {!streaming && sendNowReason && <p role="status" className="px-2 py-1 text-xs text-destructive">{sendNowReason}</p>}
      <PendingSection items={steering} steering onReorder={onReorderSteering} rowProps={rowProps} />
      <PendingSection
        items={queued}
        steering={false}
        onReorder={onReorderQueued}
        rowProps={rowProps}
      />
      {fold && (
        <button
          type="button"
          aria-expanded={fold.expanded}
          onClick={fold.onToggle}
          className="px-2 py-1 text-xs text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring [@media(pointer:coarse)]:min-h-[44px]"
        >
          {fold.label}
        </button>
      )}
    </RemovableRow>
  );
}

/** A queued message's one-line preview, with files, pastes and line comments named instead of dumped. */
function previewText({ text, extra }: PendingMessage, shown: readonly MediaAttachment[]): string {
  const { rest, comments } = splitLineComments(text);
  const { text: typed, pastes, files } = splitPastes(rest);
  const label = [
    ...(extra?.media ?? []).filter((file) => !shown.includes(file)).map((file) => `[${file.name}]`),
    ...files.map((file) => `[${file.name}]`),
    ...pastes.map(() => `[${msg("shared.agent.pasted_text")}]`),
    ...(comments.length
      ? [`[${formatMsg("shared.agent.line_comments.count", { count: comments.length })}]`]
      : []),
  ].join(" ");
  return [label, typed].filter(Boolean).join(" ");
}
