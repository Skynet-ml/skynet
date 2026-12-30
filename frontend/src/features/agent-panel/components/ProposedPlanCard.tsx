"use client";

import * as React from "react";
import { toast } from "react-toastify";
import { Copy, DotsThree, DownloadSimple } from "@/shared/ui/icons";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { Badge } from "@/shared/ui/primitives/badge";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { useCopyToClipboard } from "@/shared/ui/copy-button";
import {
  canCollapsePlan,
  collapsedPlanPreview,
  displayedPlanMarkdown,
  normalizePlanForExport,
  proposedPlanFilename,
  proposedPlanTitle,
} from "../lib/proposed-plan";

// The Markdown parser stays out of the first-load chunk, as in the agent bubble.
const MessageMarkdown = React.lazy(() =>
  import("@/shared/ui/agent/message-markdown").then((m) => ({ default: m.MessageMarkdown })),
);

function downloadPlan(filename: string, contents: string) {
  const url = URL.createObjectURL(new Blob([contents], { type: "text/markdown;charset=utf-8" }));
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  anchor.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 0);
}

/**
 * A plan-mode turn's plan as T3 Code's card: a Plan badge and the plan's
 * title, a copy and download menu, and a long plan folded to a preview.
 */
export function ProposedPlanCard({
  planMarkdown,
  children,
}: {
  planMarkdown: string;
  /** Actions under the plan, e.g. carrying it out. */
  children?: React.ReactNode;
}) {
  const [expanded, setExpanded] = React.useState(false);
  const { copy } = useCopyToClipboard();
  const title = proposedPlanTitle(planMarkdown) ?? msg("agent.plan.proposed");
  const canCollapse = canCollapsePlan(planMarkdown);
  const collapsed = canCollapse && !expanded;
  const body = collapsed
    ? collapsedPlanPreview(planMarkdown)
    : displayedPlanMarkdown(planMarkdown).markdown;
  const contents = normalizePlanForExport(planMarkdown);

  return (
    <div
      data-testid="proposed-plan"
      className="rounded-2xl border border-border/80 bg-card/70 p-4 sm:p-5"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex min-w-0 items-center gap-2">
          <Badge variant="secondary">{msg("agent.plan.badge")}</Badge>
          <h3 dir="auto" className="truncate text-sm! font-medium! text-foreground">
            {title}
          </h3>
        </div>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="ghost" size="icon-xs" className="text-muted-foreground hover:text-foreground" aria-label={msg("agent.plan.actions")}>
              <DotsThree aria-hidden="true" />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            {/* The menu closes on select, so the copy confirms with a toast, as T3 Code does. */}
            <DropdownMenuItem
              onSelect={() =>
                void copy(contents).then((ok) => ok && toast.success(msg("agent.plan.copied")))
              }
            >
              <Copy className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
              {msg("agent.plan.copy")}
            </DropdownMenuItem>
            <DropdownMenuItem
              onSelect={() => downloadPlan(proposedPlanFilename(planMarkdown), contents)}
            >
              <DownloadSimple className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
              {msg("agent.plan.download")}
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
      <div className="mt-4">
        <div className={cn("relative", collapsed && "max-h-104 overflow-hidden")}>
          {body && (
            <div className="text-sm leading-relaxed text-foreground">
              <React.Suspense fallback={<span className="whitespace-pre-wrap">{body}</span>}>
                <MessageMarkdown content={body} headingLevelOffset={3} toolNames />
              </React.Suspense>
            </div>
          )}
          {collapsed && (
            <div className="pointer-events-none absolute inset-x-0 bottom-0 h-24 bg-linear-to-t from-card/95 via-card/80 to-transparent" />
          )}
        </div>
        {canCollapse && (
          <div className="mt-4 flex justify-center">
            <Button size="sm" variant="outline" onClick={() => setExpanded((v) => !v)}>
              {expanded ? msg("agent.plan.collapse") : msg("agent.plan.expand")}
            </Button>
          </div>
        )}
      </div>
      {children && <div className="mt-4 flex flex-wrap gap-2">{children}</div>}
    </div>
  );
}
