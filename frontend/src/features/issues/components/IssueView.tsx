"use client";

import * as React from "react";

import { formatRelativeTime } from "@/shared/lib/formatters";
import { BackLink } from "@/shared/ui/back-link";
import { EmptyState } from "@/shared/ui/empty-state";
import {
  CaretDown,
  GitMerge,
  GitPullRequest,
  LinkBreak,
  PencilSimple,
  Plus,
  WarningCircle,
} from "@/shared/ui/icons";
import { LoadingState } from "@/shared/ui/loading-state";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { Input } from "@/shared/ui/primitives/input";
import { Textarea } from "@/shared/ui/primitives/textarea";
import {
  HostLink,
  IconAction,
  ItemBones,
  Markdown,
  MenuChoice,
  WriteBox,
} from "@/shared/ui/repo-item";
import type {
  IssueActions,
  IssueDetail,
  IssuePull,
  IssueState,
  IssueSummary,
  LinkedChat,
  Load,
} from "../types";
import { IssueActivity } from "./IssueActivity";
import { LabelName, StateIcon, stateName, text } from "./parts";

export interface IssueViewProps {
  issue: IssueSummary;
  detail: IssueDetail | null;
  load: Load;
  /** The chats that the user can link. */
  chats: LinkedChat[];
  actions: IssueActions;
  onBack?: () => void;
}

/** Closes or reopens the issue. A tracker with more states gets a menu of them. */
function StateButton({
  now,
  states,
  onPick,
}: {
  now: IssueState;
  states: IssueState[];
  onPick: (state: IssueState) => void;
}) {
  const others = states.filter((state) => state.id !== now.id);
  const [only] = others;
  if (!only) return null;
  const turns = others.every((state) => state.category !== now.category);
  const label = text(!turns ? "change_state" : now.category === "open" ? "close" : "reopen");
  if (others.length === 1)
    return (
      <Button type="button" size="sm" variant="secondary" onClick={() => onPick(only)}>
        {label}
      </Button>
    );
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button type="button" size="sm" variant="secondary">
          {label}
          <CaretDown aria-hidden className="size-3.5" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        {others.map((state) => (
          <DropdownMenuItem key={state.id} onSelect={() => onPick(state)}>
            <StateIcon state={state} />
            {stateName(state)}
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** One group beside the text, with a menu to change it. */
function Group({
  title,
  empty,
  change,
  menu,
  children,
}: {
  title: string;
  /** The words when the group has nothing. */
  empty: string | false;
  change: string;
  menu?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <section>
      <div className="flex min-h-8 items-center justify-between">
        <h3 className="text-sm! font-medium!">{title}</h3>
        {menu && (
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                aria-label={change}
                title={change}
                className="text-muted-foreground max-lg:size-11"
              >
                <Plus />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="max-h-72 max-w-80 min-w-44">
              {menu}
            </DropdownMenuContent>
          </DropdownMenu>
        )}
      </div>
      {empty ? <p className="text-sm text-muted-foreground">{empty}</p> : children}
    </section>
  );
}

function EditIssue({
  title,
  body,
  onSave,
  onClose,
}: {
  title: string;
  body: string;
  onSave: (change: { title: string; body: string }) => void;
  onClose: () => void;
}) {
  const [name, setName] = React.useState(title);
  const [draft, setDraft] = React.useState(body);
  return (
    <form
      className="flex flex-col gap-3"
      onSubmit={(event) => {
        event.preventDefault();
        onSave({ title: name.trim(), body: draft });
        onClose();
      }}
      onKeyDown={(event) => event.key === "Escape" && onClose()}
    >
      <Input
        dir="auto"
        autoFocus
        aria-label={text("name")}
        value={name}
        className="max-lg:min-h-11"
        onChange={(event) => setName(event.target.value)}
      />
      <Textarea
        dir="auto"
        rows={8}
        aria-label={text("description")}
        placeholder={text("description")}
        value={draft}
        onChange={(event) => setDraft(event.target.value)}
      />
      <div className="flex justify-end gap-2">
        <Button type="button" size="sm" variant="ghost" onClick={onClose}>
          {text("cancel")}
        </Button>
        <Button type="submit" size="sm" disabled={!name.trim()}>
          {text("save")}
        </Button>
      </div>
    </form>
  );
}

const PULL_COLOR: Record<IssuePull["state"], string> = {
  open: "text-[var(--success)]",
  closed: "text-[var(--danger)]",
  merged: "text-[var(--status-success)]",
};
const ROW =
  "flex min-h-8 w-full min-w-0 cursor-pointer items-center gap-2 text-start text-sm underline-offset-4 hover:underline max-lg:min-h-11";

/** One issue. The page and the pane beside a chat both show this part. */
export function IssueView({ issue, detail, load, chats, actions, onBack }: IssueViewProps) {
  const [editing, setEditing] = React.useState(false);
  const { id } = issue;
  const ready = load === "ready" ? detail : null;
  const can = (what: IssueDetail["can"][number]) => Boolean(ready?.can.includes(what));
  const free = chats.filter((chat) => !ready?.chats.some((linked) => linked.id === chat.id));

  return (
    <article className="@container flex min-h-0 min-w-0 flex-1 flex-col">
      <header className="flex flex-col gap-2 border-b border-border/60 px-4 pt-4 pb-3">
        {onBack && <BackLink label={text("back")} onClick={onBack} />}
        <div className="flex flex-wrap items-start justify-end gap-x-3 gap-y-2">
          <h2 dir="auto" className="min-w-60 flex-1 text-lg! font-semibold break-words">
            {issue.title}{" "}
            <bdi className="font-normal text-muted-foreground tabular-nums">{issue.key}</bdi>
          </h2>
          <div className="flex items-center gap-1">
            {can("edit") && (
              <IconAction
                label={text("edit")}
                icon={PencilSimple}
                aria-pressed={editing}
                onClick={() => setEditing(!editing)}
              />
            )}
            <HostLink label={text("open_host")} url={issue.url} />
            {ready && (
              <div className="ms-1 flex items-center gap-2">
                {can("state") && (
                  <StateButton
                    now={issue.state}
                    states={ready.states}
                    onPick={(state) => actions.setState(id, state)}
                  />
                )}
                <Button type="button" size="sm" onClick={() => actions.startChat(id)}>
                  {text("start")}
                </Button>
              </div>
            )}
          </div>
        </div>
        <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
          <span className="inline-flex items-center gap-1.5">
            <StateIcon state={issue.state} />
            {stateName(issue.state)}
          </span>
          <bdi>{issue.repository}</bdi>
          <bdi>{issue.author}</bdi>
          <span>{formatRelativeTime(issue.createdAt)}</span>
          {ready && !ready.can.length && <span>{text("read_only")}</span>}
        </div>
      </header>
      {load === "failed" ? (
        <EmptyState
          variant="compact"
          icon={WarningCircle}
          title={text("failed_one")}
          action={{ label: text("retry"), onClick: actions.reload }}
        />
      ) : !ready ? (
        <LoadingState name="issue" skeleton={<ItemBones />} />
      ) : (
        <div className="min-h-0 flex-1 overflow-y-auto px-4 py-4">
          <div className="grid gap-x-10 gap-y-6 @4xl:grid-cols-[minmax(0,1fr)_16rem] @4xl:grid-rows-[auto_1fr]">
            <div className="min-w-0 max-w-3xl">
              {editing ? (
                <EditIssue
                  title={issue.title}
                  body={ready.body}
                  onSave={(change) => actions.edit(id, change)}
                  onClose={() => setEditing(false)}
                />
              ) : ready.body ? (
                <Markdown body={ready.body} />
              ) : (
                <p className="text-sm text-muted-foreground">{text("no_description")}</p>
              )}
            </div>
            <div className="min-w-0 @4xl:col-start-2 @4xl:row-span-2 @4xl:row-start-1">
              <Details issue={issue} detail={ready} free={free} actions={actions} />
            </div>
            <div className="min-w-0 max-w-3xl">
              <section aria-label={text("activity")} className="flex flex-col gap-4">
                <h3 className="text-sm! font-medium!">{text("activity")}</h3>
                {ready.hasOlder && (
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    className="-ms-3 self-start"
                    onClick={() => actions.loadOlder(id)}
                  >
                    {text("older")}
                  </Button>
                )}
                {ready.commentsFailed ? (
                  <p role="status" className="text-sm text-muted-foreground">
                    {text("comments_failed")}
                  </p>
                ) : ready.events.length ? (
                  <IssueActivity events={ready.events} />
                ) : (
                  <p className="text-sm text-muted-foreground">{text("no_activity")}</p>
                )}
                {can("comment") && (
                  <WriteBox
                    hint={text("comment_hint")}
                    action={text("comment")}
                    onSend={(body) => actions.comment(id, body)}
                  />
                )}
              </section>
            </div>
          </div>
        </div>
      )}
    </article>
  );
}

/** Labels, people, chats and pull requests: beside the text, or under it on a narrow screen. */
function Details({
  issue,
  detail,
  free,
  actions,
}: {
  issue: IssueSummary;
  detail: IssueDetail;
  free: LinkedChat[];
  actions: IssueActions;
}) {
  const { id, labels, assignees } = issue;
  const { can, allLabels, people, chats, pulls } = detail;
  return (
    <div className="grid grid-cols-1 gap-x-10 gap-y-4 @md:grid-cols-2 @4xl:grid-cols-1">
      <Group
        title={text("chats")}
        empty={!chats.length && text("no_chats")}
        change={text("link_chat")}
        menu={
          free.length > 0 &&
          free.map((chat) => (
            <DropdownMenuItem key={chat.id} onSelect={() => actions.linkChat(id, chat)}>
              <bdi className="truncate">{chat.title}</bdi>
            </DropdownMenuItem>
          ))
        }
      >
        <ul>
          {chats.map((chat) => (
            <li key={chat.id} className="flex items-center gap-1">
              <button type="button" className={ROW} onClick={() => actions.openChat(chat.id)}>
                <bdi className="truncate">{chat.title}</bdi>
              </button>
              <IconAction
                label={text("unlink_chat", { title: chat.title })}
                icon={LinkBreak}
                onClick={() => actions.unlinkChat(id, chat.id)}
              />
            </li>
          ))}
        </ul>
      </Group>
      {pulls.length > 0 && (
        <Group title={text("pulls")} empty={false} change="">
          <ul>
            {pulls.map((pull) => {
              const Glyph = pull.state === "merged" ? GitMerge : GitPullRequest;
              return (
                <li key={pull.id}>
                  <button type="button" className={ROW} onClick={() => actions.openPull(pull.id)}>
                    <Glyph
                      role="img"
                      aria-label={text(`pull_${pull.state}`)}
                      className={`size-4 shrink-0 ${PULL_COLOR[pull.state]}`}
                    />
                    <bdi className="truncate">{pull.title}</bdi>
                    <bdi className="shrink-0 text-muted-foreground">#{pull.number}</bdi>
                  </button>
                  {pull.closes && (
                    <p className="ps-6 text-xs text-muted-foreground">{text("closes")}</p>
                  )}
                </li>
              );
            })}
          </ul>
        </Group>
      )}
      <Group
        title={text("assignees")}
        empty={!assignees.length && text("no_assignees")}
        change={text("change_assignees")}
        menu={
          can.includes("assignees") &&
          people.map((person) => {
            const on = assignees.includes(person);
            return (
              <MenuChoice
                key={person}
                many
                selected={on}
                onSelect={() =>
                  actions.setAssignees(
                    id,
                    on ? assignees.filter((name) => name !== person) : [...assignees, person],
                  )
                }
              >
                <bdi className="truncate">{person}</bdi>
              </MenuChoice>
            );
          })
        }
      >
        <p className="flex flex-wrap gap-x-3 gap-y-1 text-sm">
          {assignees.map((person) => (
            <bdi key={person}>{person}</bdi>
          ))}
        </p>
      </Group>
      <Group
        title={text("labels")}
        empty={!labels.length && text("no_labels")}
        change={text("change_labels")}
        menu={
          can.includes("labels") &&
          allLabels.map((label) => {
            const on = labels.some((one) => one.name === label.name);
            return (
              <MenuChoice
                key={label.name}
                many
                selected={on}
                onSelect={() =>
                  actions.setLabels(
                    id,
                    on ? labels.filter((one) => one.name !== label.name) : [...labels, label],
                  )
                }
              >
                <LabelName {...label} />
              </MenuChoice>
            );
          })
        }
      >
        <p className="flex flex-wrap gap-x-3 gap-y-1 text-sm">
          {labels.map((label) => (
            <LabelName key={label.name} {...label} />
          ))}
        </p>
      </Group>
    </div>
  );
}
