"use client";

import { useState } from "react";
import { toast } from "react-toastify";

import { useToolNames } from "@/features/agent-panel";
import {
  ChatIssueLinks,
  Issues,
  IssueView,
  type IssueActions,
  type IssueDetail,
  type IssueEvent,
  type IssueSummary,
  type Load,
} from "@/features/issues";
import type { ScreenTexts } from "@/shared/lib/screen-texts";
import { AgentThread, ChatTranscript, Composer } from "@/shared/ui/agent";
import { PreviewFrame } from "../preview-frame";
import samples from "./issues-sample.json";
import { REPOSITORIES, sampleDetail, sampleIssues, sampleLabels } from "./issues-sample";

const { en, he } = samples;
const CASES = (["page", "chat"] as const).map((value) => ({
  value,
  label: { en: en.cases[value], he: he.cases[value] },
}));

export function IssuesPreview({ texts, now }: { texts: ScreenTexts; now: number }) {
  return (
    <PreviewFrame
      texts={texts}
      states={["ready", "loading", "failed", "empty", "long"]}
      cases={CASES}
    >
      {({ state, current, he: hebrew }) => (
        <Sample state={state} inChat={current === "chat"} he={hebrew} now={now} />
      )}
    </PreviewFrame>
  );
}

function Sample({
  state,
  inChat,
  he: hebrew,
  now,
}: {
  state: string;
  inChat: boolean;
  he: boolean;
  now: number;
}) {
  const words = hebrew ? he : en;
  const [load, setLoad] = useState<Load>(
    state === "loading" || state === "failed" ? state : "ready",
  );
  const [issues, setIssues] = useState<IssueSummary[]>(() =>
    state === "empty" ? [] : sampleIssues(words, now, state === "long"),
  );
  const [all, setAll] = useState<Record<string, IssueDetail>>(() =>
    Object.fromEntries(issues.map((issue) => [issue.id, sampleDetail(words, issue, now)])),
  );
  const [openId, setOpenId] = useState<string | null>(inChat ? (issues[0]?.id ?? null) : null);
  const [more, setMore] = useState(state === "long");
  const [draft, setDraft] = useState("");
  const toolNames = useToolNames(undefined);

  const change = (id: string, next: Partial<IssueSummary>, happened?: Happened) => {
    setIssues((list) =>
      list.map((issue) =>
        issue.id === id ? { ...issue, ...next, updatedAt: new Date().toISOString() } : issue,
      ),
    );
    if (happened) add(id, happened);
  };
  const edit = (id: string, make: (detail: IssueDetail) => Partial<IssueDetail>) =>
    setAll((map) => (map[id] ? { ...map, [id]: { ...map[id], ...make(map[id]) } } : map));
  const add = (id: string, happened: Happened) =>
    edit(id, (detail) => ({
      events: [
        ...detail.events,
        {
          ...happened,
          id: crypto.randomUUID(),
          author: "you",
          createdAt: new Date().toISOString(),
        } as IssueEvent,
      ],
    }));
  const find = (id: string) => issues.find((issue) => issue.id === id);
  /** What a changed list gained or lost, for the activity. */
  const step = <K extends "labeled" | "assigned">(before: string[], after: string[], kind: K) => {
    const added = after.find((name) => !before.includes(name));
    const gone = before.find((name) => !after.includes(name));
    return {
      kind: added ? kind : kind === "labeled" ? ("unlabeled" as const) : ("unassigned" as const),
      what: added ?? gone ?? "",
    };
  };

  const actions: IssueActions = {
    reload: () => setLoad("ready"),
    create: ({ repository, title, body }) => {
      const base = sampleIssues(words, now, false)[5];
      if (!base) return;
      const at = new Date().toISOString();
      const issue: IssueSummary = {
        ...base,
        id: crypto.randomUUID(),
        key: "#215",
        repository,
        title,
        createdAt: at,
        updatedAt: at,
      };
      setIssues((list) => [issue, ...list]);
      setAll((map) => ({
        ...map,
        [issue.id]: { ...sampleDetail(words, base, now), body, allLabels: sampleLabels(words) },
      }));
      setOpenId(issue.id);
    },
    edit: (id, { title, body }) => {
      const renamed = find(id)?.title !== title;
      change(id, { title }, renamed ? { kind: "renamed", what: title } : undefined);
      edit(id, () => ({ body }));
    },
    comment: (id, body) =>
      change(id, { comments: (find(id)?.comments ?? 0) + 1 }, { kind: "comment", body }),
    setState: (id, next) => {
      const was = find(id)?.state.category;
      const kind =
        was === next.category ? "moved" : next.category === "closed" ? "closed" : "reopened";
      change(id, { state: next }, { kind, what: next.name });
    },
    setLabels: (id, labels) => {
      const names = (list: IssueSummary["labels"] = []) => list.map((label) => label.name);
      change(id, { labels }, step(names(find(id)?.labels), names(labels), "labeled"));
    },
    setAssignees: (id, assignees) =>
      change(
        id,
        { assignees, assignedToMe: assignees.includes("you") },
        step(find(id)?.assignees ?? [], assignees, "assigned"),
      ),
    loadOlder: (id) =>
      edit(id, (detail) => ({
        hasOlder: false,
        events: [
          {
            id: "old",
            kind: "comment",
            author: "dev-one",
            createdAt: new Date(now - 90 * 3_600_000).toISOString(),
            body: words.old,
          },
          ...detail.events,
        ],
      })),
    startChat: () => toast.success(words.started),
    openChat: () => toast.info(words.opened),
    openPull: () => toast.info(words.opened),
    linkChat: (id, chat) => edit(id, (detail) => ({ chats: [...detail.chats, chat] })),
    unlinkChat: (id, chat) =>
      edit(id, (detail) => ({ chats: detail.chats.filter((one) => one.id !== chat) })),
  };

  const chats = words.chats.map((title, index) => ({ id: `chat-${index}`, title }));
  const open = issues.find((issue) => issue.id === openId);
  const detail = (load === "ready" && openId && all[openId]) || null;

  if (!inChat)
    return (
      <Issues
        issues={issues}
        load={load}
        repositories={REPOSITORIES}
        openId={openId}
        onOpen={setOpenId}
        detail={detail}
        detailLoad={load}
        chats={chats}
        actions={actions}
        onMore={more ? () => setMore(false) : undefined}
      />
    );
  return (
    <div className="flex h-full flex-col">
      <header className="flex min-h-11 items-center justify-between gap-2 border-b border-border/40 px-4">
        <span className="truncate text-sm">{words.chats[0]}</span>
        <ChatIssueLinks
          issues={issues.slice(0, state === "long" ? 3 : 1)}
          onOpen={(id) => setOpenId(open?.id === id ? null : id)}
        />
      </header>
      <div className="flex min-h-0 flex-1">
        <section
          className={
            open ? "hidden min-w-0 flex-1 flex-col md:flex" : "flex min-w-0 flex-1 flex-col"
          }
          aria-label={words.mainArea}
        >
          <AgentThread streaming={false} isEmpty={false} emptyState={null} scrollDeps={[]}>
            <ChatTranscript
              toolNames={toolNames}
              messages={[
                { role: "user", content: words.ask },
                { role: "assistant", content: words.reply },
              ]}
              streaming={false}
              editAndResend={() => false}
              editable={false}
            />
          </AgentThread>
          <Composer
            value={draft}
            onChange={setDraft}
            onSubmit={() => setDraft("")}
            placeholder=""
            streaming={false}
            attachments={false}
            dictation={false}
          />
        </section>
        {open && (
          <aside className="flex w-full min-w-0 flex-col overflow-auto border-s border-border/40 md:w-[30rem]">
            <IssueView
              key={open.id}
              issue={open}
              detail={detail}
              load={load}
              chats={chats}
              actions={actions}
            />
          </aside>
        )}
      </div>
    </div>
  );
}

type Happened =
  | { kind: "comment"; body: string }
  | { kind: Exclude<IssueEvent["kind"], "comment">; what: string };
