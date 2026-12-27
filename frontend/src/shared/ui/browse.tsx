"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { PanelHeading } from "@/shared/ui/panel-heading";
import { SearchInput } from "@/shared/ui/search-input";

/** The part of a page where the user finds something to add: a title, a search and the results. */
export function BrowseSection({
  title,
  action,
  query,
  onQuery,
  searchLabel,
  noMatch,
  children,
}: {
  title: string;
  /** A button at the end of the title row. */
  action?: React.ReactNode;
  query: string;
  onQuery: (query: string) => void;
  searchLabel: string;
  /** Shows in place of the results when the search finds nothing. */
  noMatch?: string | false;
  children: React.ReactNode;
}) {
  return (
    <section className="flex flex-col gap-2.5">
      <div className="flex items-center justify-between gap-2">
        <PanelHeading className="mb-0">{title}</PanelHeading>
        {action}
      </div>
      <SearchInput
        size="sm"
        type="search"
        value={query}
        onChange={(event) => onQuery(event.target.value)}
        onClear={() => onQuery("")}
        placeholder={searchLabel}
        aria-label={searchLabel}
      />
      {children}
      {noMatch && (
        <p role="status" className="py-4 text-center text-sm text-muted-foreground">
          {noMatch}
        </p>
      )}
    </section>
  );
}

/** The results in titled groups of cards. A group longer than `limit` opens with a click. */
export function BrowseGroups<Entry>({
  groups,
  limit = Infinity,
  children,
}: {
  groups: Array<{ id: string; title: string; entries: Entry[] }>;
  limit?: number;
  /** Renders one entry as a keyed `BrowseCard`. */
  children: (entry: Entry) => React.ReactNode;
}) {
  const id = React.useId();
  const [expanded, setExpanded] = React.useState<ReadonlySet<string>>(new Set());

  return groups.map((group) => {
    const open = expanded.has(group.id) || group.entries.length <= limit;
    return (
      <div key={group.id} className="flex flex-col gap-1.5">
        {group.title && (
          <h4 id={`${id}-${group.id}`} className="text-xs font-medium text-muted-foreground">
            {group.title}
          </h4>
        )}
        <ul className="grid grid-cols-1 gap-1.5 sm:grid-cols-2">
          {(open ? group.entries : group.entries.slice(0, limit)).map(children)}
        </ul>
        {!open && (
          <button
            type="button"
            aria-describedby={group.title ? `${id}-${group.id}` : undefined}
            onClick={() => setExpanded((now) => new Set(now).add(group.id))}
            className="cursor-pointer self-start rounded-md px-1 text-xs font-medium text-foreground/70 outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
          >
            {msg("shared.agent.show_more")}
          </button>
        )}
      </div>
    );
  });
}

/** One thing to add: its logo, name and one line about it. Other props go to the card's button. */
export function BrowseCard({
  logo,
  title,
  badges,
  description,
  trailing,
  action,
  className,
  ...button
}: {
  logo: React.ReactNode;
  title: string;
  badges?: React.ReactNode;
  description?: string | null;
  /** An icon at the end of the card's own button. */
  trailing?: React.ReactNode;
  /** A second button next to the card's own. */
  action?: React.ReactNode;
} & Omit<React.ComponentProps<"button">, "title" | "children" | "type">) {
  return (
    <li
      className={cn(
        "flex min-w-0 items-center gap-1 rounded-lg border border-border/50 transition-colors hover:bg-muted/40",
        action && "pe-1.5",
        className,
      )}
    >
      <button
        type="button"
        className="flex min-w-0 flex-1 cursor-pointer items-center gap-2.5 rounded-lg px-3 py-2 text-start outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-default disabled:opacity-50"
        {...button}
      >
        {logo}
        <span className="flex min-w-0 flex-1 flex-col gap-0.5">
          <span className="flex min-w-0 items-center gap-2">
            <span dir="auto" className="truncate text-sm font-medium">
              {title}
            </span>
            {badges}
          </span>
          {description && (
            <span dir="auto" className="truncate text-xs text-muted-foreground">
              {description}
            </span>
          )}
        </span>
        {trailing}
      </button>
      {action}
    </li>
  );
}
