"use client";

import { msg } from "@/shared/lib/messages";
import {
  ArrowRight,
  CheckCircle,
  ChatText,
  LinkSimple,
  PencilSimple,
  Tag,
  Target,
  User,
  type Icon,
} from "@/shared/ui/icons";
import { Reactions } from "@/shared/ui/item-reactions";
import { Byline, Markdown } from "@/shared/ui/repo-item";
import { cn } from "@/shared/lib/utils";
import type { IssueActions, IssueEvent } from "../types";

const ICONS: Record<IssueEvent["kind"], Icon> = {
  comment: ChatText,
  closed: CheckCircle,
  reopened: Target,
  labeled: Tag,
  unlabeled: Tag,
  assigned: User,
  unassigned: User,
  renamed: PencilSimple,
  referenced: LinkSimple,
  moved: ArrowRight,
};

export function IssueActivity({
  events,
  onReact,
}: {
  events: readonly IssueEvent[];
  /** Missing when this account cannot react. */
  onReact?: IssueActions["react"];
}) {
  return (
    <ol className="flex flex-col gap-5">
      {events.map((event) => {
        const Glyph = ICONS[event.kind];
        return (
          <li key={event.id} className="flex min-w-0 gap-3">
            <Glyph
              aria-hidden
              className={cn(
                "mt-0.5 size-4 shrink-0 text-muted-foreground",
                event.kind === "moved" && "rtl:-scale-x-100",
              )}
            />
            <div className="min-w-0 flex-1">
              <Byline
                author={event.author}
                at={event.createdAt}
                did={
                  event.kind === "comment"
                    ? undefined
                    : msg(`issues.did_${event.kind}`, { what: event.what })
                }
              />
              {event.kind === "comment" && (
                <>
                  <Markdown body={event.body} />
                  <Reactions
                    reactions={event.reactions}
                    onReact={onReact && ((...reaction) => onReact(event.id, ...reaction))}
                  />
                </>
              )}
            </div>
          </li>
        );
      })}
    </ol>
  );
}
