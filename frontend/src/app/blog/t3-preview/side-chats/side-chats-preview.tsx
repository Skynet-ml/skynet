"use client";

import { useEffect, useRef, useState, useSyncExternalStore } from "react";

import { ChatThreadSkeleton, ToolCallRow, useToolNames } from "@/features/agent-panel";
import { provideTexts, SideChats, type SideChat, type Texts } from "@/features/side-chats";
import { noteCliModels } from "@/shared/lib/cli-providers";
import { getActiveLocale } from "@/shared/lib/runtime-locale";
import type { CatalogModel } from "@/shared/types/api";
import {
  AgentThread,
  ChatTranscript,
  Composer,
  ComposerModelMenu,
  type AgentMessage,
} from "@/shared/ui/agent";
import type { AgentToolCall } from "@/shared/ui/agent/types";
import { Segmented } from "@/shared/ui/segmented";
import bar from "../preview-bar.json";
import { switchTo } from "../preview-switch";
import samples from "./side-chats-sample.json";

type State = keyof typeof bar.en.states;

const EFFORTS = ["low", "medium", "high", "xhigh"];
const model = (value: string, label: string, efforts = EFFORTS): CatalogModel => ({
  value,
  label,
  display_name: label,
  provider: value.split("/")[0] ?? "",
  supports_thinking: true,
  reasoning_efforts: efforts,
  default_reasoning_effort: "medium",
  supports_vision: true,
  available: true,
  featured: true,
});
const OPUS = model("claude-code/opus", "Opus 5.6");
const HAIKU = model("claude-code/haiku", "Haiku 5.5", EFFORTS.slice(0, 3));
const CODEX = model("codex-cli/gpt-5.5", "GPT-5.5");
const MODELS = [
  OPUS,
  model("claude-code/sonnet", "Sonnet 5.6"),
  HAIKU,
  CODEX,
  model("codex-cli/gpt-5.4-mini", "GPT-5.4 mini", EFFORTS.slice(0, 3)),
  model("copilot/gpt-5.5", "GPT-5.5"),
  model("opencode/kimi-k2", "Kimi K2", []),
  model("acp:cursor/grok-code", "Grok Code", []),
  {
    ...model("openrouter/anthropic/claude-opus-5.6", "Claude Opus 5.6"),
    provider: "anthropic",
  },
  {
    ...model("openrouter/openai/gpt-5.5", "GPT-5.5"),
    provider: "openai",
  },
];
noteCliModels(MODELS.filter((row) => !row.value.startsWith("openrouter/")));
const MENU = { models: MODELS, allModels: MODELS, side: "local" as const };

const isStepCall = () => true;
const stepKind = () => "search" as const;
const renderToolCall = (call: AgentToolCall) => <ToolCallRow call={call} />;
const clock = (ms: number) =>
  `${Math.floor(ms / 60000)}:${String(Math.floor(ms / 1000) % 60).padStart(2, "0")}`;

interface PreviewProps {
  texts: Texts;
  now: number;
}

/** The page draws in the browser only: the server does not know the language of client texts. */
export function SideChatsPreview(props: PreviewProps) {
  const inBrowser = useSyncExternalStore(
    () => () => {},
    () => true,
    () => false,
  );
  return inBrowser && <Preview {...props} />;
}

function readCall(id: string, at: number, done: boolean): AgentToolCall {
  return {
    id,
    tool: "read_file",
    reason: "",
    status: done ? "done" : "running",
    startedAt: at,
    endedAt: done ? at + 1200 : null,
    payload: { arguments: { path: "src/session/store.ts" } },
  };
}

function sampleChats(words: typeof samples.en, now: number): SideChat[] {
  const states = ["done", "running", "running", "failed"] as const;
  return words.chats
    .map((item, i): SideChat => {
      const messages: AgentMessage[] = [
        { role: "user", content: item.ask, createdAt: now - 90000 },
      ];
      if (item.reply)
        messages.push({
          role: "assistant",
          content: item.reply,
          toolCalls: [readCall(`call-${i}`, now - 80000, i !== 1)],
        });
      return {
        id: `side-${i}`,
        name: item.name,
        state: states[i] ?? null,
        waiting: i === 2,
        elapsedMs: [14000, 41000, 63000, 8000][i] ?? null,
        detail: item.detail,
        messages,
        load: "ready",
        error: states[i] === "failed" ? words.error : null,
        model: ([OPUS, HAIKU, CODEX][i] ?? OPUS).value,
        effort: i === 1 ? "low" : "high",
      };
    })
    .sort((a, b) => Number(b.state === "running") - Number(a.state === "running"));
}

/** A main chat and its side pane with the side chats. Replies are samples that stream in. */
function Preview({ texts, now }: PreviewProps) {
  provideTexts(texts);
  const he = getActiveLocale() === "he";
  const bars = bar[he ? "he" : "en"];
  const words = samples[he ? "he" : "en"];
  const [chats, setChats] = useState(() => sampleChats(words, now));
  const [openId, setOpenId] = useState<string | null>(null);
  const [state, setState] = useState<State>("ready");
  const [draft, setDraft] = useState("");
  const [mainModel, setMainModel] = useState<string | null>(OPUS.value);
  const [mainEffort, setMainEffort] = useState<string | null>("high");
  const [main, setMain] = useState<AgentMessage[]>([
    { role: "user", content: words.mainAsk },
    { role: "assistant", content: words.mainReply },
  ]);
  const toolNames = useToolNames(undefined);
  const timers = useRef(new Map<string, ReturnType<typeof setInterval>>());
  const count = useRef(0);
  useEffect(() => {
    const all = timers.current;
    return () => all.forEach(clearInterval);
  }, []);
  useEffect(() => {
    const tick = setInterval(
      () =>
        setChats((all) =>
          all.map((c) =>
            c.state === "running" ? { ...c, elapsedMs: (c.elapsedMs ?? 0) + 1000 } : c,
          ),
        ),
      1000,
    );
    return () => clearInterval(tick);
  }, []);

  const patch = (id: string, next: (chat: SideChat) => Partial<SideChat>) =>
    setChats((all) => all.map((c) => (c.id === id ? { ...c, ...next(c) } : c)));
  const halt = (id: string) => {
    clearInterval(timers.current.get(id));
    timers.current.delete(id);
  };
  const settle = (messages: AgentMessage[]) =>
    messages.map((m) => ({
      ...m,
      toolCalls: m.toolCalls?.map((c) => ({
        ...c,
        status: "done" as const,
        endedAt: c.endedAt ?? Date.now(),
      })),
    }));

  const send = (id: string, message: string) => {
    halt(id);
    const reply = words.replies[count.current++ % words.replies.length] ?? "";
    const at = Date.now();
    patch(id, (c) => ({
      name: c.name ?? message,
      state: "running",
      waiting: false,
      elapsedMs: 0,
      error: null,
      detail: message,
      messages: [
        ...settle(c.messages),
        { role: "user", content: message, createdAt: at },
        { role: "assistant", content: "", toolCalls: [readCall(`call-${at}`, at, false)] },
      ],
    }));
    let step = 0;
    timers.current.set(
      id,
      setInterval(() => {
        step += 1;
        const shown = reply.slice(0, Math.max(0, step - 15) * 4);
        const done = shown.length === reply.length;
        if (done) halt(id);
        patch(id, (c) => {
          const messages = step > 14 ? settle(c.messages) : [...c.messages];
          const last = messages.pop();
          if (last) messages.push({ ...last, content: shown });
          return {
            messages,
            state: done ? "done" : "running",
            detail: shown ? shown.split("\n")[0] : c.detail,
          };
        });
      }, 80),
    );
  };

  const create = (first?: string) => {
    const id = crypto.randomUUID();
    setState("ready");
    setChats((all) => [
      {
        id,
        name: null,
        state: null,
        elapsedMs: null,
        messages: [],
        load: "ready",
        model: mainModel,
        effort: mainEffort,
      },
      ...all,
    ]);
    setOpenId(id);
    if (first) send(id, first);
  };

  const show = (next: State) => {
    setState(next);
    setOpenId(next === "loading" || next === "failed" ? (chats[0]?.id ?? null) : null);
  };
  const shown =
    state === "empty"
      ? []
      : chats.map((c) =>
          state === "loading" || state === "failed"
            ? { ...c, load: state }
            : state === "long"
              ? { ...c, name: words.long, detail: words.long }
              : c,
        );

  return (
    <div className="flex h-dvh flex-col bg-background">
      {/* The mark of the dev server covers the message box. */}
      <style>{"nextjs-portal { display: none }"}</style>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-border/40 px-4 py-2 text-sm">
        {(Object.keys(bars.states) as State[]).map((name) => (
          <button
            key={name}
            type="button"
            aria-pressed={state === name}
            className="cursor-pointer underline-offset-4 aria-pressed:underline"
            onClick={() => show(name)}
          >
            {bars.states[name]}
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
      <div className="flex min-h-0 flex-1">
        <section className="hidden min-w-0 flex-1 flex-col md:flex" aria-label={words.main}>
          <AgentThread
            streaming={false}
            isEmpty={false}
            emptyState={null}
            scrollDeps={[main.length]}
          >
            <ChatTranscript
              toolNames={toolNames}
              messages={main}
              streaming={false}
              editAndResend={() => false}
              editable={false}
            />
          </AgentThread>
          <Composer
            value={draft}
            onChange={setDraft}
            onSubmit={() => {
              setMain((all) => [...all, { role: "user", content: draft }]);
              setDraft("");
            }}
            placeholder={words.mainPlaceholder}
            streaming={false}
            attachments={false}
            dictation={false}
            barEnd={
              <ComposerModelMenu
                {...MENU}
                value={mainModel}
                onChange={setMainModel}
                effort={mainEffort}
                onEffortChange={setMainEffort}
              />
            }
            slash={{
              commands: [
                {
                  name: "side",
                  aliases: ["btw"],
                  description: texts["side_chats.command"]?.[he ? "he" : "en"] ?? "",
                  argHint: texts["side_chats.command_hint"]?.[he ? "he" : "en"],
                },
              ],
              run: (_, question) => {
                setDraft("");
                create(question.trim());
              },
            }}
          />
        </section>
        <aside
          aria-label={words.pane}
          className="flex w-full min-w-0 flex-col border-s border-border/40 md:w-[26rem]"
        >
          <SideChats
            chats={shown}
            openId={openId}
            onOpen={(id) => {
              // A side chat with no message goes away when the user leaves it.
              if (!id) setChats((all) => all.filter((c) => c.messages.length));
              setOpenId(id);
            }}
            modelMenu={() => MENU}
            formatElapsed={clock}
            transcript={{ toolNames, renderToolCall, isStepCall, stepKind }}
            loading={<ChatThreadSkeleton />}
            actions={{
              create: () => create(),
              send,
              stop: (id) => {
                halt(id);
                patch(id, (c) => ({
                  state: "stopped",
                  waiting: false,
                  messages: settle(c.messages),
                }));
              },
              setModel: (id, model) => patch(id, () => ({ model })),
              setEffort: (id, effort) => patch(id, () => ({ effort })),
              addToChat: (id) => {
                const chat = chats.find((c) => c.id === id);
                const last = chat?.messages.at(-1);
                if (last)
                  setMain((all) => [
                    ...all,
                    {
                      role: "user",
                      content: `${words.added.replace("{name}", chat?.name ?? "")}\n\n${last.content}`,
                    },
                  ]);
              },
              reload: () => {
                setState("loading");
                setTimeout(() => setState("ready"), 1500);
              },
            }}
          />
        </aside>
      </div>
    </div>
  );
}
