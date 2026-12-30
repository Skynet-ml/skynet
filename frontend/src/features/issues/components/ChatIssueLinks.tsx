"use client";

import { msg } from "@/shared/lib/messages";
import { CaretDown } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import type { IssueState } from "../types";
import { StateIcon } from "./parts";

const CLASS = "gap-1.5 max-lg:min-h-11";

export interface ChatIssue {
  id: string;
  key: string;
  title: string;
  /** Null until the tracker answers. */
  state: IssueState | null;
}

/** The issues of a chat, in its header. One opens at once; more than one open from a menu. */
export function ChatIssueLinks({
  issues,
  onOpen,
}: {
  issues: readonly ChatIssue[];
  onOpen: (id: string) => void;
}) {
  const [first] = issues;
  if (!first) return null;
  if (issues.length === 1)
    return (
      <Button
        type="button"
        variant="ghost"
        size="sm"
        className={CLASS}
        aria-label={msg("issues.open_issue", { key: first.key, title: first.title })}
        onClick={() => onOpen(first.id)}
      >
        {first.state && <StateIcon state={first.state} />}
        <bdi>{first.key}</bdi>
      </Button>
    );
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button type="button" variant="ghost" size="sm" className={CLASS}>
          {first.state && <StateIcon state={first.state} />}
          {msg("issues.many", { n: issues.length })}
          <CaretDown aria-hidden className="size-3.5" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="max-w-80">
        {issues.map((issue) => (
          <DropdownMenuItem key={issue.id} onSelect={() => onOpen(issue.id)}>
            {issue.state && <StateIcon state={issue.state} />}
            <bdi className="shrink-0 text-muted-foreground">{issue.key}</bdi>
            <bdi className="truncate">{issue.title}</bdi>
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
