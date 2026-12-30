"use client";

import { useState, useSyncExternalStore } from "react";
import { toast } from "react-toastify";
import {
  ChatPullRequest,
  provideTexts,
  PullRequests,
  type Load,
  type PullActions,
  type PullDetail,
  type PullEvent,
  type PullSummary,
  type Texts,
} from "@/features/pull-requests";
import { useToolNames } from "@/features/agent-panel";
import { getActiveLocale } from "@/shared/lib/runtime-locale";
import { AgentThread, ChatTranscript, Composer } from "@/shared/ui/agent";
import { provideScreenTexts, type ScreenTexts } from "@/shared/lib/screen-texts";
import { Segmented } from "@/shared/ui/segmented";
import bar from "../preview-bar.json";
import { switchTo } from "../preview-switch";
import { useSampleGuides } from "../review-guides/sample-guides";
import { sampleDetail, samplePulls } from "./pull-requests-sample";
import samples from "./pull-requests-sample.json";

type State = keyof typeof bar.en.states;
type Layout = "page" | "chat";
interface PreviewProps {
  texts: Texts;
  guideTexts: ScreenTexts;
  now: number;
}

/** Each sample pull request shows another state of its guide; the others have a guide. */
const GUIDES = {
  "acme/desktop#211": "stale",
  "acme/server#98": "none",
  "acme/server#95": "failed",
  "acme/desktop#207": "writing",
} as const;

/** The sample ages use the clock of the browser, so the page renders only there. */
export function PullRequestsPreview(props: PreviewProps) {
  const inBrowser = useSyncExternalStore(
    () => () => {},
    () => true,
    () => false,
  );
  return inBrowser && <Preview {...props} />;
}

const details = (words: typeof samples.en, pulls: PullSummary[], now: number) =>
  Object.fromEntries(pulls.map((p) => [p.id, sampleDetail(words, p, now)]));

function Preview({ texts, guideTexts, now }: PreviewProps) {
  provideTexts(texts);
  provideScreenTexts(guideTexts);
  const he = getActiveLocale() === "he";
  const bars = bar[he ? "he" : "en"];
  const words = samples[he ? "he" : "en"];
  const [state, setState] = useState<State>("ready");
  const [layout, setLayout] = useState<Layout>("page");
  const [pulls, setPulls] = useState(() => samplePulls(words, now, false));
  const [all, setAll] = useState<Record<string, PullDetail>>(() => details(words, pulls, now));
  const [openId, setOpenId] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const guide = useSampleGuides(he, now, (id) => GUIDES[id as keyof typeof GUIDES] ?? "ready");
  const toolNames = useToolNames(undefined);

  const show = (next: State) => {
    const list = samplePulls(words, now, next === "long");
    setState(next);
    setPulls(next === "empty" ? [] : list);
    setAll(details(words, list, now));
    if (next === "empty") setOpenId(null);
  };
  const pick = (next: Layout) => {
    setLayout(next);
    setOpenId(null);
  };
  const editPull = (id: string, change: Partial<PullSummary>) =>
    setPulls((list) => list.map((p) => (p.id === id ? { ...p, ...change } : p)));
  const edit = (id: string, change: (d: PullDetail) => Partial<PullDetail>) =>
    setAll((map) => (map[id] ? { ...map, [id]: { ...map[id], ...change(map[id]) } } : map));
  const fresh = (body: string) => ({
    id: crypto.randomUUID(),
    author: "you",
    body,
    createdAt: new Date().toISOString(),
  });
  const editThread = (
    id: string,
    thread: string,
    change: (t: Extract<PullEvent, { kind: "thread" }>) => PullEvent,
  ) =>
    edit(id, (d) => ({
      events: d.events.map((e) => (e.kind === "thread" && e.id === thread ? change(e) : e)),
    }));

  const actions: PullActions = {
    reload: () => show("ready"),
    openInChat: () => toast.success(words.chatStarted),
    merge: (id) => {
      editPull(id, { state: "merged" });
      edit(id, () => ({ canMerge: false, actions: ["revert", "delete-branch"] }));
    },
    run: (id, action) => {
      const swap = (from: string, to: PullDetail["actions"][number]) =>
        edit(id, (d) => ({ actions: d.actions.map((a) => (a === from ? to : a)) }));
      if (action === "ready" || action === "draft") {
        editPull(id, { isDraft: action === "draft" });
        swap(action, action === "draft" ? "ready" : "draft");
      } else if (action === "close" || action === "reopen") {
        editPull(id, { state: action === "close" ? "closed" : "open" });
        edit(id, () => ({ canMerge: action === "reopen" }));
        swap(action, action === "close" ? "reopen" : "close");
      } else if (action === "enable-auto-merge" || action === "disable-auto-merge") {
        const on = action === "enable-auto-merge";
        edit(id, () => ({ autoMerge: on }));
        swap(action, on ? "disable-auto-merge" : "enable-auto-merge");
      } else if (action === "update-branch") {
        edit(id, () => ({ behindBy: 0 }));
      } else toast.success(words.done);
    },
    comment: (id, body) =>
      edit(id, (d) => ({ events: [...d.events, { kind: "comment", ...fresh(body) }] })),
    reply: (id, thread, body) =>
      editThread(id, thread, (t) => ({ ...t, comments: [...t.comments, fresh(body)] })),
    resolve: (id, thread, resolved) => editThread(id, thread, (t) => ({ ...t, resolved })),
    setViewed: (id, path, viewed) =>
      edit(id, (d) => ({
        files: d.files.map((f) => (f.path === path ? { ...f, viewed: viewed ? "yes" : "no" } : f)),
      })),
    submitReview: (id, { verdict, body, comments }) => {
      edit(id, (d) => ({
        events: [
          ...d.events,
          { kind: "review", verdict, ...fresh(body) },
          ...comments.map(
            (c): PullEvent => ({
              kind: "thread",
              id: c.id,
              path: c.path,
              line: c.line,
              resolved: false,
              createdAt: new Date().toISOString(),
              comments: [fresh(c.text)],
            }),
          ),
        ],
      }));
      if (verdict !== "comment")
        editPull(id, {
          review: verdict === "approve" ? "approved" : "changes-requested",
          reviewRequested: false,
        });
    },
    loadNewCommits: (id) => edit(id, () => ({ newCommits: 0 })),
  };

  const load: Load = state === "loading" || state === "failed" ? state : "ready";
  const chatPull = pulls[0];
  const shownId = layout === "chat" ? chatPull?.id : openId;
  const detail = (load === "ready" && shownId && all[shownId]) || null;

  return (
    <div className="flex h-dvh flex-col bg-background">
      <style>{"nextjs-portal { display: none }"}</style>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-border/40 px-4 py-2 text-sm">
        <div className="w-full sm:w-[28rem]">
          <Segmented
            label="Layout"
            value={layout}
            onChange={pick}
            options={(["page", "chat"] as const).map((value) => ({
              value,
              label: words.layouts[value],
            }))}
          />
        </div>
        {(Object.keys(bars.states) as State[]).map((name) => (
          <button
            key={name}
            type="button"
            aria-pressed={state === name}
            className="cursor-pointer underline-offset-4 aria-pressed:underline"
            onClick={() => show(name)}
          >
            {name === "ready" ? words.ready : bars.states[name]}
          </button>
        ))}
        <span className="flex-1" />
        <div className="w-44">
          <Segmented
            label="Language"
            value={he ? "he" : "en"}
            onChange={(next) => switchTo("app_locale", next)}
            options={[
              { value: "he", label: bars.hebrew },
              { value: "en", label: "English" },
            ]}
          />
        </div>
        {(["light", "dark"] as const).map((theme) => (
          <button
            key={theme}
            type="button"
            className="cursor-pointer underline underline-offset-4"
            onClick={() => switchTo("app_color_theme", theme)}
          >
            {bars[theme]}
          </button>
        ))}
      </div>
      {layout !== "chat" ? (
        <main className="min-h-0 flex-1 overflow-auto">
          <PullRequests
            key={layout}
            pulls={pulls}
            load={load}
            openId={openId}
            onOpen={setOpenId}
            detail={detail}
            detailLoad={load}
            actions={actions}
            guide={guide}
          />
        </main>
      ) : (
        <div className="flex min-h-0 flex-1">
          <section className="hidden min-w-0 flex-1 flex-col md:flex" aria-label={words.main}>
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
          <aside className="flex w-full min-w-0 flex-col overflow-auto border-s border-border/40 md:w-[30rem]">
            {chatPull && (
              <ChatPullRequest
                pull={chatPull}
                detail={detail}
                load={load}
                actions={actions}
                guide={guide}
              />
            )}
          </aside>
        </div>
      )}
    </div>
  );
}
