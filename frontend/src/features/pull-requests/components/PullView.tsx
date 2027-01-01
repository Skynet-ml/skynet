"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { Counts } from "@/features/submit/diff";
import { RunsAbout } from "@/features/workflows";
import { useCommandKey } from "@/shared/hooks/use-command-key";
import { formatRelativeTime } from "@/shared/lib/formatters";
import { msg } from "@/shared/lib/messages";
import { pullCommit, pullTarget, type PullTarget } from "@/shared/lib/pull-links";
import { BackLink } from "@/shared/ui/back-link";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { CopyButton } from "@/shared/ui/copy-button";
import { CountPill } from "@/shared/ui/count-badge";
import { EmptyState } from "@/shared/ui/empty-state";
import { LoadingState } from "@/shared/ui/loading-state";
import { ChatsCircle, DotsThree, PencilSimple, WarningCircle } from "@/shared/ui/icons";
import { EditItem } from "@/shared/ui/item-details";
import { Reactions } from "@/shared/ui/item-reactions";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { Switch } from "@/shared/ui/primitives/switch";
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
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { useSummaryLink } from "../hooks/use-summary-link";
import { text } from "../text";
import { AppAccessNote } from "./AppAccessNote";
import type {
  DraftComment,
  GuideSlot,
  Load,
  MergeMethod,
  PullAction,
  PullActions,
  PullDetail,
  PullSummary,
  SetDrafts,
} from "../types";
import { StateIcon, stateName } from "./parts";
import { PullActivity, type TalkActions } from "./PullActivity";
import { PullArtifacts } from "./PullArtifacts";
import { PullCode } from "./PullCode";
import { PullDetails } from "./PullDetails";
import { Readiness } from "./Readiness";
import { ReviewButton } from "./ReviewButton";

export interface PullViewProps {
  pull: PullSummary;
  /** The link that opened it. It can name a tab, a comment, a file or a commit. */
  link?: string;
  /** Another number goes to the place of the same link again. */
  linkTurn?: number;
  detail: PullDetail | null;
  load: Load;
  actions: PullActions;
  /** Line comments that are not sent yet. */
  drafts: DraftComment[];
  setDrafts: SetDrafts;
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
  /** `keep`: this project uses the method first from now on. */
  onMerge: (method: MergeMethod, keep: boolean) => void;
}) {
  const [open, setOpen] = React.useState(false);
  const [method, setMethod] = React.useState<MergeMethod>(detail.mergeMethods[0] ?? "merge");
  const [keep, setKeep] = React.useState(false);
  const mayKeep = usePairedMay("POST /local/engine/v1/sourceControl/setMergeMethod");
  const { stack } = detail;
  const place = stack?.layers.findIndex((layer) => layer.number === pull.number) ?? -1;
  // The merge of one part of a stack also merges the open parts below it.
  const merged =
    stack && place >= 0
      ? stack.layers.slice(0, place + 1).filter((layer) => layer.state === "open")
      : [];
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
        title={
          stack
            ? text("stack_merge_ask", { n: merged.length, base: stack.base })
            : text("merge_ask", { base: pull.baseBranch })
        }
        description={<bdi>{pull.title}</bdi>}
        confirmLabel={text(`merge_${method}`)}
        cancelLabel={text("cancel")}
        onConfirm={() => {
          onMerge(method, keep && method !== detail.mergeMethods[0]);
          setOpen(false);
        }}
      >
        {merged.length > 1 && (
          <ul className="flex flex-col gap-1 text-sm">
            {merged.map((layer) => (
              <li key={layer.number} className="truncate">
                <bdi>
                  {layer.title} #{layer.number}
                </bdi>
              </li>
            ))}
          </ul>
        )}
        {detail.mergeMethods.length > 1 && (
          <Segmented
            size="sm"
            label={text("merge_method")}
            value={method}
            onChange={setMethod}
            options={detail.mergeMethods.map((value) => ({ value, label: text(`merge_${value}`) }))}
          />
        )}
        {method !== (detail.mergeMethods[0] ?? "merge") && (
          <label className="flex min-h-8 cursor-pointer items-center justify-between gap-3 text-sm">
            {text("merge_keep")}
            <Switch checked={keep} disabled={!mayKeep} onCheckedChange={setKeep} aria-label={text("merge_keep")} />
          </label>
        )}
      </ConfirmDialog>
    </>
  );
}

/** Actions that the user cannot simply take back. */
const ASKS = ["close", "delete-branch", "revert", "enable-auto-merge", "rebase-stack"] as const;
type Asked = (typeof ASKS)[number];
type MenuAction = PullAction | "rebase-stack";
const asks = (action: MenuAction): action is Asked => (ASKS as readonly string[]).includes(action);

/** The actions of the menu. A stack merges and rebases as one, so it has its own actions. */
function menuActions(detail: PullDetail | null): MenuAction[] {
  if (!detail) return [];
  const own = detail.actions.filter((action) => action !== "update-branch");
  if (!detail.stack) return own;
  const { can, autoMerge, queue } = detail;
  return [
    ...own.filter((action) => action !== "enable-auto-merge"),
    ...(can.autoMergeStack && !autoMerge && !queue ? (["enable-auto-merge"] as const) : []),
    ...(can.rebaseStack ? (["rebase-stack"] as const) : []),
  ];
}

const TARGET_TABS: Record<PullTarget["kind"], string> = {
  code: "code",
  diff: "code",
  commits: "timeline",
  timeline: "timeline",
  checks: "summary",
  summary: "summary",
  artifacts: "artifacts",
};

/** One pull request. The page and the pane beside a chat all show this part. */
export function PullView({
  pull,
  link = "",
  linkTurn = 0,
  detail,
  load,
  actions,
  drafts,
  setDrafts,
  guide,
  onBack,
}: PullViewProps) {
  const [tab, setTab] = React.useState("summary");
  // The place that the link names, until the user goes to another tab.
  const [target, setTarget] = React.useState<PullTarget | null>(null);
  const [commit, setCommit] = React.useState<string | null>(null);
  const [seen, setSeen] = React.useState<string | null>(null);
  const linkKey = `${linkTurn} ${link}`;
  if (detail && linkKey !== seen) {
    setSeen(linkKey);
    const next = pullTarget(link, detail.can.artifacts);
    setTarget(next);
    if (next) setTab(TARGET_TABS[next.kind]);
    if (next && TARGET_TABS[next.kind] === "code") setCommit(pullCommit(link));
  }
  const { root, checks, description } = useSummaryLink(target);
  const [reviewOpen, setReviewOpen] = React.useState(false);
  const [asked, setAsked] = React.useState<Asked | null>(null);
  const { id } = pull;
  const open = pull.state === "open";
  const [editing, setEditing] = React.useState(false);
  const menu = menuActions(detail);
  const act = (action: MenuAction) => {
    if (action === "rebase-stack") actions.runStack("rebase");
    else if (detail?.stack && action === "enable-auto-merge")
      actions.runStack(action, detail.mergeMethods[0]);
    else if (detail?.stack && action === "disable-auto-merge") actions.runStack(action);
    else actions.run(id, action);
  };
  const mayWrite = usePairedMay("POST /local/engine/v1/pullReviews/comment");
  const mayStart = usePairedMay("POST /local/engine/v1/pullRequests/prepare");
  const talk: TalkActions = mayWrite
    ? {
        onReply: (thread, body) => actions.reply(id, thread, body),
        onResolve: (thread, resolved) => actions.resolve(id, thread, resolved),
        onReact: actions.react,
        onEdit: actions.editComment,
      }
    : {};
  useCommandKey("pullRequest.copyNumber", () => {
    navigator.clipboard.writeText(`#${pull.number}`).then(
      () => toast.success(text("number_copied")),
      () => toast.error(msg("clipboard.copy_failed")),
    );
  });

  return (
    <article className="@container flex min-h-0 min-w-0 flex-1 flex-col">
      <AppAccessNote host={new URL(pull.url).host} repository={pull.repository} />
      <header className="flex flex-col gap-2 px-4 pt-4 pb-2">
        {onBack && <BackLink label={text("back")} onClick={onBack} />}
        <div className="flex flex-wrap items-start justify-end gap-x-3 gap-y-2">
          <h2 dir="auto" className="min-w-60 flex-1 text-lg! font-semibold break-words">
            {pull.title}{" "}
            <bdi className="font-normal text-muted-foreground tabular-nums">#{pull.number}</bdi>
          </h2>
          <div className="flex items-center gap-1">
            <CopyButton
              text={`#${pull.number}`}
              ariaLabel={text("copy_number")}
              copiedAriaLabel={text("number_copied")}
              onCopyError={() => toast.error(msg("clipboard.copy_failed"))}
              size="icon-sm"
              className="text-muted-foreground max-lg:size-11"
            />
            {detail?.can.edit && load === "ready" && (
              <IconAction
                label={msg("issues.edit")}
                icon={PencilSimple}
                aria-pressed={editing}
                onClick={() => {
                  setTab("summary");
                  setEditing(!editing);
                }}
              />
            )}
            <IconAction
              label={text("work")}
              icon={ChatsCircle}
              disabled={!mayStart}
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
                      onSelect={() => (asks(action) ? setAsked(action) : act(action))}
                    >
                      {text(
                        action === "disable-auto-merge" && detail?.queue
                          ? "action_leave-queue"
                          : `action_${action}`,
                      )}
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
                          // The user can write another comment while the review goes out.
                          if (sent) setDrafts((now) => now.filter((draft) => !drafts.includes(draft)));
                          return sent;
                        });
                    }}
                  />
                )}
                <MergeButton
                  pull={pull}
                  detail={detail}
                  onMerge={(method, keep) => {
                    if (keep) actions.keepMethod(method);
                    if (detail.stack) actions.runStack("merge", method);
                    else actions.merge(id, method);
                  }}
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
          if (asked) act(asked);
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
        <Tabs
          value={tab}
          onValueChange={(next) => {
            setTab(next);
            setTarget(null);
          }}
          className="flex min-h-0 flex-1 flex-col gap-0">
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
            {detail.can.artifacts && (
              <TabsTrigger value="artifacts" className={cn(TAB_CLASS, "flex-none")}>
                {text("artifacts")}
              </TabsTrigger>
            )}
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
          <TabsContent
            ref={root}
            value="summary"
            className="min-h-0 flex-1 overflow-y-auto px-4 py-4"
          >
            <div className="grid gap-x-10 gap-y-6 @4xl:grid-cols-[minmax(0,1fr)_20rem]">
              <div className="flex flex-col gap-5 @4xl:order-2">
                {open && (
                  <div ref={checks}>
                    <Readiness
                      pull={pull}
                      detail={detail}
                      linked={target?.kind === "checks"}
                      onChat={mayStart ? (task) => actions.openInChat(id, task) : undefined}
                      onUpdateBranch={() => actions.run(id, "update-branch")}
                    />
                  </div>
                )}
                <PullDetails pull={pull} detail={detail} actions={actions} />
              </div>
              <div className="flex min-w-0 max-w-3xl flex-col gap-6">
                <RunsAbout url={pull.url} />
                <section ref={description} aria-label={text("description")}>
                  {editing ? (
                    <EditItem
                      title={pull.title}
                      body={detail.body}
                      onSave={actions.edit}
                      onClose={() => setEditing(false)}
                    />
                  ) : detail.body ? (
                    <Markdown body={detail.body} />
                  ) : (
                    <p className="text-sm text-muted-foreground">{text("no_description")}</p>
                  )}
                  <Reactions
                    reactions={detail.reactions}
                    onReact={mayWrite ? (content, on) => actions.react(null, content, on) : undefined}
                  />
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
              <PullActivity
                events={detail.events}
                anchor={target?.kind === "timeline" ? target.anchor : null}
                onMissing={actions.reload}
                {...talk}
              />
              {mayWrite && (
                <WriteBox
                  hint={text("comment_hint")}
                  action={text("comment")}
                  onSend={(body) => actions.comment(id, body)}
                />
              )}
            </div>
          </TabsContent>
          <TabsContent value="code" className="min-h-0 flex-1 overflow-y-auto">
            <PullCode
              detail={detail}
              drafts={drafts}
              setDrafts={setDrafts}
              target={target?.kind === "diff" ? target : null}
              commit={commit}
              onAllCommits={() => setCommit(null)}
              onViewed={mayWrite ? (path, viewed) => actions.setViewed(id, path, viewed) : undefined}
              actions={actions}
              {...talk}
            />
          </TabsContent>
          {detail.can.artifacts && (
            <TabsContent value="artifacts" className="min-h-0 flex-1 overflow-y-auto">
              <PullArtifacts key={detail.head} url={pull.url} read={actions.artifacts} />
            </TabsContent>
          )}
        </Tabs>
      )}
    </article>
  );
}
