"use client";

import * as React from "react";

import { formatRelativeTime } from "@/shared/lib/formatters";
import { cn } from "@/shared/lib/utils";
import { MessageMarkdown, RawText } from "@/shared/ui/agent/lazy-message-markdown";
import { ArrowSquareOut, Check, type Icon } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { DropdownMenuItem } from "@/shared/ui/primitives/dropdown-menu";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { Bone } from "@/shared/ui/skeleton";
import { StatusDot, type StatusTone } from "@/shared/ui/status-badge";
import { TooltipButton } from "@/shared/ui/tooltip-button";

/*
 * The parts that the pages of a code host share: pull requests and issues.
 */

/** A list alone, then the list beside the open item. A narrow screen shows one of the two. */
export function ItemPage({
  title,
  action,
  toolbar,
  view,
  children,
}: {
  title: string;
  /** The main action of the page, level with the title. */
  action?: React.ReactNode;
  toolbar: React.ReactNode;
  /** The open item. */
  view: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <div className="flex h-full min-h-0 w-full flex-1">
      <section
        aria-label={title}
        className={cn(
          "min-w-0 flex-col",
          view
            ? "hidden w-[22rem] shrink-0 border-e border-border/60 lg:flex"
            : "mx-auto flex w-full max-w-4xl",
        )}
      >
        <div className="flex min-h-14 items-center justify-between gap-3 px-4 pt-3 pb-2">
          <h1 className="text-lg! font-semibold">{title}</h1>
          {action}
        </div>
        {toolbar}
        <div className="min-h-0 flex-1 overflow-y-auto border-t border-border/60">{children}</div>
      </section>
      {view && <div className="flex min-w-0 flex-1 flex-col">{view}</div>}
    </div>
  );
}

/** One row of the list: the state glyph, the title, and quiet lines under it. */
export function ItemRow({
  current,
  onOpen,
  icon,
  title,
  children,
}: {
  current: boolean;
  onOpen: () => void;
  icon: React.ReactNode;
  title: string;
  children: React.ReactNode;
}) {
  return (
    <li className="border-b border-border/40">
      <button
        type="button"
        aria-current={current || undefined}
        onClick={onOpen}
        className="flex w-full cursor-pointer gap-2.5 px-4 py-3 text-start transition-colors hover:bg-accent/55 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring aria-[current]:bg-accent"
      >
        {icon}
        <span className="flex min-w-0 flex-1 flex-col gap-1">
          <bdi className="line-clamp-2 text-sm font-medium break-words">{title}</bdi>
          {children}
        </span>
      </button>
    </li>
  );
}

export function ItemListBones() {
  return (
    <div className="flex flex-col">
      {["w-3/4", "w-1/2", "w-2/3", "w-3/5", "w-1/2"].map((width, n) => (
        <div key={n} className="flex flex-col gap-2 border-b border-border/40 px-4 py-3.5">
          <Bone className={cn("h-3.5", width)} />
          <Bone className="h-2.5 w-2/5" />
        </div>
      ))}
    </div>
  );
}

export function ItemBones() {
  return (
    <div className="flex flex-col gap-4 px-4 py-5">
      {["w-40", "w-56", "w-48", "w-full", "w-full", "w-2/3"].map((width, n) => (
        <Bone key={n} className={cn("h-4", width)} />
      ))}
    </div>
  );
}

/** One choice of a menu, with a check at the chosen one. */
export function MenuChoice({
  selected,
  many = false,
  onSelect,
  children,
}: {
  selected: boolean;
  /** More than one choice can be on, so the menu stays open. */
  many?: boolean;
  onSelect: () => void;
  children: React.ReactNode;
}) {
  return (
    <DropdownMenuItem
      role={many ? "menuitemcheckbox" : "menuitemradio"}
      aria-checked={selected}
      onSelect={(event) => {
        if (many) event.preventDefault();
        onSelect();
      }}
    >
      <span className="flex min-w-0 flex-1 items-center gap-2">{children}</span>
      <Check aria-hidden className={cn("size-3.5", !selected && "invisible")} />
    </DropdownMenuItem>
  );
}

/** A status in words, with its dot. */
export function Mark({ tone, children }: { tone: StatusTone; children: React.ReactNode }) {
  return (
    <span className="inline-flex min-w-0 items-center gap-1.5 text-xs">
      <StatusDot status={tone} size="sm" />
      <span className="truncate">{children}</span>
    </span>
  );
}

export function IconAction({
  label,
  icon: Glyph,
  className,
  ...props
}: { label: string; icon: Icon } & Omit<React.ComponentProps<typeof Button>, "children">) {
  return (
    <TooltipButton tooltip={label}>
      <Button
        type="button"
        variant="ghost"
        size="icon-sm"
        aria-label={label}
        className={cn("shrink-0 text-muted-foreground max-lg:size-11", className)}
        {...props}
      >
        <Glyph />
      </Button>
    </TooltipButton>
  );
}

/** Opens the item on its code host. */
export function HostLink({ label, url }: { label: string; url: string }) {
  return (
    <TooltipButton tooltip={label}>
      <Button
        asChild
        aria-label={label}
        variant="ghost"
        size="icon-sm"
        className="text-muted-foreground max-lg:size-11"
      >
        <a href={url} target="_blank" rel="noreferrer" aria-label={label}>
          <ArrowSquareOut />
        </a>
      </Button>
    </TooltipButton>
  );
}

/** A text box with one send button: a comment or a reply. */
export function WriteBox({
  hint,
  action,
  onSend,
}: {
  hint: string;
  action: string;
  /** False brings the text back, because the host did not take it. */
  onSend: (body: string) => void | Promise<boolean>;
}) {
  const [body, setBody] = React.useState("");
  const send = () => {
    if (!body.trim()) return;
    void Promise.resolve(onSend(body.trim())).then((sent) => {
      if (sent === false) setBody((now) => now || body);
    });
    setBody("");
  };
  return (
    <div className="flex items-end gap-2">
      <Textarea
        dir="auto"
        rows={1}
        value={body}
        aria-label={hint}
        placeholder={hint}
        className="min-h-9 flex-1 text-sm"
        onChange={(event) => setBody(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) send();
        }}
      />
      <Button type="button" variant="secondary" disabled={!body.trim()} onClick={send}>
        {action}
      </Button>
    </div>
  );
}

export function Markdown({ body }: { body: string }) {
  return (
    <div dir="auto" className="text-sm leading-relaxed break-words">
      <React.Suspense fallback={<RawText text={body} />}>
        <MessageMarkdown content={body} headingLevelOffset={2} />
      </React.Suspense>
    </div>
  );
}

/** Who did it, what they did, and when. */
export function Byline({ author, at, did }: { author: string; at: string; did?: React.ReactNode }) {
  return (
    <p className="flex min-w-0 flex-wrap items-baseline gap-x-1.5 text-xs text-muted-foreground">
      <bdi className="font-medium text-foreground">{author}</bdi>
      {did && <span>{did}</span>}
      <span>{formatRelativeTime(at)}</span>
    </p>
  );
}
