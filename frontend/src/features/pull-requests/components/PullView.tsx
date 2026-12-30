"use client";

import * as React from "react";

import { Counts } from "@/features/submit/diff";
import { formatRelativeTime } from "@/shared/lib/formatters";
import { BackLink } from "@/shared/ui/back-link";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { CountPill } from "@/shared/ui/count-badge";
import { EmptyState } from "@/shared/ui/empty-state";
import { LoadingState } from "@/shared/ui/loading-state";
import { ChatsCircle, DotsThree, WarningCircle } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import {
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  UNDERLINE_TABS_LIST_CLASS,
  UNDERLINE_TABS_TRIGGER_CLASS,
} from "@/shared/ui/primitives/tabs";
import { Segmented } from "@/shared/ui/segmented";
import { HostLink, IconAction, ItemBones, Markdown, WriteBox } from "@/shared/ui/repo-item";
import { cn } from "@/shared/lib/utils";
import { text } from "../text";
import type {
  DraftComment,
  GuideSlot,
  Load,
  MergeMethod,
  PullAction,
  PullActions,
  PullDetail,
  PullSummary,
} from "../types";
import { StateIcon, stateName } from "./parts";
import { PullActivity } from "./PullActivity";
import { PullCode } from "./PullCode";
import { Readiness } from "./Readiness";
import { ReviewButton } from "./ReviewButton";

export interface PullViewProps {
  pull: PullSummary;
  detail: PullDetail | null;
  load: Load;
  actions: PullActions;
  /** Line comments that are not sent yet. */
  drafts: DraftComment[];
  setDrafts: (next: DraftComment[]) => void;
  guide?: GuideSlot;
  onBack?: () => void;
}

const TAB_CLASS = cn(
  UNDERLINE_TABS_TRIGGER_CLASS,
  "after:absolute after:inset-x-0 after:-bottom-px after:h-0.5 after:bg-transparent data-[state=active]:after:bg-primary",
);

function MergeButton({
  pull,
  detail,
  onMerge,
}: {
  pull: PullSummary;
  detail: PullDetail;
  onMerge: (method: MergeMethod) => void;
}) {
  const [open, setOpen] = React.useState(false);
  const [method, setMethod] = React.useState<MergeMethod>(detail.mergeMethods[0] ?? "merge");
  return (
    <>
      <Button
        type="button"
        size="sm"
        disabled={!detail.canMerge || detail.newCommits > 0}
        onClick={() => setOpen(true)}
      >
        {text("merge_merge")}
      </Button>
      <ConfirmDialog
        open={open}
        onOpenChange={setOpen}
        title={text("merge_ask", { base: pull.baseBranch })}
        description={<bdi>{pull.title}</bdi>}
        confirmLabel={text(`merge_${method}`)}
        cancelLabel={text("cancel")}
        onConfirm={() => {
          onMerge(method);
          setOpen(false);
        }}
      >
        {detail.mergeMethods.length > 1 && (
          <Segmented
            size="sm"
            label={text("merge_method")}
            value={method}
            onChange={setMethod}
            options={detail.mergeMethods.map((value) => ({ value, label: text(`merge_${value}`) }))}
          />
        )}
      </ConfirmDialog>
    </>
  );
}

/** Actions that the user cannot simply take back. */
const ASKS = ["close", "delete-branch", "revert", "enable-auto-merge"] as const;
type Asked = (typeof ASKS)[number];
const asks = (action: PullAction): action is Asked => (ASKS as readonly string[]).includes(action);

/** One pull request. The page and the pane beside a chat all show this part. */
export function PullView({
  pull,
  detail,
  load,
  actions,
  drafts,
  setDrafts,
  guide,
  onBack,
}: PullViewProps) {
  const [tab, setTab] = React.useState("summary");
  const [reviewOpen, setReviewOpen] = React.useState(false);
  const [asked, setAsked] = React.useState<Asked | null>(null);
  const { id } = pull;
  const open = pull.state === "open";
  const menu = (detail?.actions ?? []).filter((action) => action !== "update-branch");
  const reply = (thread: string, body: string) => actions.reply(id, thread, body);
  const resolve = (thread: string, resolved: boolean) => actions.resolve(id, thread, resolved);

  return (
    <article className="@container flex min-h-0 min-w-0 flex-1 flex-col">
      <header className="flex flex-col gap-2 px-4 pt-4 pb-2">
        {onBack && <BackLink label={text("back")} onClick={onBack} />}
        <div className="flex flex-wrap items-start justify-end gap-x-3 gap-y-2">
          <h2 dir="auto" className="min-w-60 flex-1 text-lg! font-semibold break-words">
            {pull.title}{" "}
            <bdi className="font-normal text-muted-foreground tabular-nums">#{pull.number}</bdi>
          </h2>
          <div className="flex items-center gap-1">
            <IconAction
              label={text("work")}
              icon={ChatsCircle}
              onClick={() => actions.openInChat(id, "open")}
            />
            <HostLink label={text("open_host")} url={pull.url} />
            {menu.length > 0 && (
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon-sm"
                    aria-label={text("more")}
                    className="text-muted-foreground max-lg:size-11"
                  >
                    <DotsThree />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  {menu.map((action) => (
                    <DropdownMenuItem
                      key={action}
                      onSelect={() => (asks(action) ? setAsked(action) : actions.run(id, action))}
                    >
                      {text(`action_${action}`)}
                    </DropdownMenuItem>
                  ))}
                </DropdownMenuContent>
              </DropdownMenu>
            )}
            {open && detail && load === "ready" && (
              <div className="ms-1 flex items-center gap-2">
                {detail.verdicts.length > 0 && (
                  <ReviewButton
                    verdicts={detail.verdicts}
                    pending={drafts.length}
                    open={reviewOpen}
                    onOpenChange={setReviewOpen}
                    onSubmit={(verdict, body) => {
                      return actions
                        .submitReview(id, { verdict, body, comments: drafts })
                        .then((sent) => {
                          if (sent) setDrafts([]);
                          return sent;
                        });
                    }}
                  />
                )}
                <MergeButton
                  pull={pull}
                  detail={detail}
                  onMerge={(method) => actions.merge(id, method)}
                />
              </div>
            )}
          </div>
        </div>
        <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
          <span className="inline-flex items-center gap-1.5">
            <StateIcon pull={pull} />
            {stateName(pull)}
          </span>
          <bdi>{pull.repository}</bdi>
          <bdi>{pull.author}</bdi>
          <bdi dir="ltr" className="max-w-full truncate font-mono text-[11px]">
            {pull.headBranch} → {pull.baseBranch}
          </bdi>
          <Counts added={pull.additions} removed={pull.deletions} />
          <span>{formatRelativeTime(pull.updatedAt)}</span>
        </div>
      </header>
      <ConfirmDialog
        open={asked !== null}
        onOpenChange={(next) => !next && setAsked(null)}
        title={asked ? text(`ask_${asked}`, { branch: pull.headBranch, base: pull.baseBranch }) : ""}
        description={<bdi>{pull.title}</bdi>}
        confirmLabel={asked ? text(`action_${asked}`) : ""}
        cancelLabel={text("cancel")}
        onConfirm={() => {
          if (asked) actions.run(id, asked);
          setAsked(null);
        }}
      />
      {load === "failed" ? (
        <EmptyState
          variant="compact"
          icon={WarningCircle}
          title={text("failed_one")}
          action={{ label: text("retry"), onClick: actions.reload }}
        />
      ) : load === "loading" || !detail ? (
        <LoadingState name="pull-request" skeleton={<ItemBones />} />
      ) : (
        <Tabs value={tab} onValueChange={setTab} className="flex min-h-0 flex-1 flex-col gap-0">
          <TabsList className={cn(UNDERLINE_TABS_LIST_CLASS, "shrink-0 justify-start px-2")}>
            <TabsTrigger value="summary" className={cn(TAB_CLASS, "flex-none")}>
              {text("summary")}
            </TabsTrigger>
            {guide && (
              <TabsTrigger value="guide" className={cn(TAB_CLASS, "flex-none")}>
                {text("guide")}
              </TabsTrigger>
            )}
            <TabsTrigger value="timeline" className={cn(TAB_CLASS, "flex-none")}>
              {text("activity")}
            </TabsTrigger>
            <TabsTrigger value="code" className={cn(TAB_CLASS, "flex-none gap-1.5")}>
              {text("code")}
              <CountPill>{detail.files.length}</CountPill>
            </TabsTrigger>
          </TabsList>
          {detail.newCommits > 0 && (
            <div
              role="status"
              className="flex shrink-0 items-center gap-3 border-b border-border/70 bg-muted/50 px-4 py-1.5 text-sm"
            >
              <span className="flex-1">{text("new_commits", { n: detail.newCommits })}</span>
              <Button
                type="button"
                variant="ghost"
                size="xs"
                onClick={() => actions.loadNewCommits(id)}
              >
                {text("load_new")}
              </Button>
            </div>
          )}
          <TabsContent value="summary" className="min-h-0 flex-1 overflow-y-auto px-4 py-4">
            <div className="grid gap-x-10 gap-y-6 @4xl:grid-cols-[minmax(0,1fr)_20rem]">
              {open && (
                <div className="@4xl:order-2">
                  <Readiness
                    pull={pull}
                    detail={detail}
                    onChat={(task) => actions.openInChat(id, task)}
                    onUpdateBranch={() => actions.run(id, "update-branch")}
                  />
                </div>
              )}
              <div className="flex min-w-0 max-w-3xl flex-col gap-6">
                <section aria-label={text("description")}>
                  {detail.body ? (
                    <Markdown body={detail.body} />
                  ) : (
                    <p className="text-sm text-muted-foreground">{text("no_description")}</p>
                  )}
                </section>
              </div>
            </div>
          </TabsContent>
          {guide && (
            <TabsContent value="guide" className="flex min-h-0 flex-1 flex-col">
              {guide({
                pull,
                detail,
                drafts,
                setDrafts,
                openReview:
                  open && detail.verdicts.length > 0 ? () => setReviewOpen(true) : undefined,
              })}
            </TabsContent>
          )}
          <TabsContent value="timeline" className="min-h-0 flex-1 overflow-y-auto px-4 py-4">
            <div className="flex max-w-3xl flex-col gap-4">
              <PullActivity events={detail.events} onReply={reply} onResolve={resolve} />
              <WriteBox
                hint={text("comment_hint")}
                action={text("comment")}
                onSend={(body) => actions.comment(id, body)}
              />
            </div>
          </TabsContent>
          <TabsContent value="code" className="min-h-0 flex-1 overflow-y-auto">
            <PullCode
              detail={detail}
              drafts={drafts}
              setDrafts={setDrafts}
              onViewed={(path, viewed) => actions.setViewed(id, path, viewed)}
              onReply={reply}
              onResolve={resolve}
            />
          </TabsContent>
        </Tabs>
      )}
    </article>
  );
}
