"use client";

import { useEffect, useRef, useState } from "react";
import { toast } from "react-toastify";
import {
  HelpDialog,
  helpEntries,
  HelpItems,
  type HelpKind,
  type SendState,
} from "@/features/ask-for-help";
import { EditorSetting, OpenInEditorItems } from "@/features/open-in-editor";
import { PopOutItem, PopOutWindow, PoppedOutNotice } from "@/features/pop-out";
import {
  CopyPromptLinkItems,
  makePromptLink,
  PromptLinkDialog,
  PromptLinkErrorDialog,
  PromptLinkNote,
  readPromptLink,
  type LinkedPrompt,
  type PromptLinkError,
} from "@/features/prompt-links";
import {
  ReadAloudBar,
  ReadAloudButton,
  ReadAloudSettings,
  type ReadAloudSettingsValue,
  type ReadSpeed,
  type ReadState,
} from "@/features/read-aloud";
import {
  DEFAULT_SHORTCUT,
  SnapShotDialog,
  SnapShotItem,
  SnapShotSettings,
  type SnapSettings,
  type SnapSource,
} from "@/features/snap-shot";
import type { EditorList } from "@/shared/lib/desktop-editors";
import type { ScreenTexts } from "@/shared/lib/screen-texts";
import type { MediaAttachment } from "@/shared/ui/agent/media-attachments";
import {
  ChatsCircle,
  Code,
  FileCode,
  GitDiff,
  Info,
  LinkSimple,
  MagnifyingGlass,
} from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogTitle } from "@/shared/ui/primitives/dialog";
import { SettingsHeading } from "@/shared/ui/settings-row";
import { PreviewFrame } from "../preview-frame";
import samples from "./chat-actions-sample.json";
import { AddMenu, SampleChat, SampleMenu, SampleSwitch, type Words } from "./sample-chat";

const EDITORS: EditorList = {
  editors: [
    { id: "vscode", label: "VS Code" },
    { id: "zed", label: "Zed" },
    { id: "webstorm", label: "WebStorm" },
  ],
  chosen: "zed",
};

export function ChatActionsPreview({ texts }: { texts: ScreenTexts }) {
  return (
    <PreviewFrame texts={texts} cases={samples.cases}>
      {({ current, he }) => {
        const words = samples[he ? "he" : "en"];
        const Case =
          {
            editor: EditorCase,
            "pop-out": PopOutCase,
            links: LinksCase,
            help: HelpCase,
            snap: SnapCase,
            read: ReadCase,
          }[current] ?? SettingsCase;
        return (
          <div className="flex h-full min-h-0 flex-col">
            <Case words={words} />
          </div>
        );
      }}
    </PreviewFrame>
  );
}

const fill = (text: string, values: Record<string, string>) =>
  text.replace(/\{(\w+)\}/g, (_, key: string) => values[key] ?? "");

function EditorCase({ words }: { words: Words }) {
  const [list, setList] = useState(EDITORS);
  const items = (path: string | null) => (
    <OpenInEditorItems
      list={list}
      fileManager="Finder"
      onOpen={(id) => {
        const name = list.editors.find((editor) => editor.id === id)?.label ?? id;
        setList({ ...list, chosen: id });
        toast(fill(path ? words.openedFile : words.openedFolder, { name, path: path ?? "" }));
      }}
      onShowInFiles={() => toast(fill(words.shown, { path: path ?? "~/code/shop" }))}
    />
  );
  return (
    <>
      <SampleSwitch
        value={list.chosen ? "all" : "none"}
        options={[
          { value: "all", label: words.editors },
          { value: "none", label: words.noEditors },
        ]}
        onChange={(next) => setList(next === "all" ? EDITORS : { editors: [], chosen: null })}
      />
      <SampleChat
        words={words}
        header={<SampleMenu label={words.menu}>{items(null)}</SampleMenu>}
        afterReply={
          <ul aria-label={words.files} className="mt-3 border border-border/60">
            {["src/cart/total.ts:14", "src/cart/total.test.ts"].map((path) => (
              <li
                key={path}
                className="flex items-center gap-2 border-b border-border/40 ps-3 pe-1 py-0.5 text-sm last:border-b-0"
              >
                <FileCode className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
                <bdi dir="ltr" className="min-w-0 flex-1 truncate text-start">
                  {path}
                </bdi>
                <SampleMenu label={words.diff} icon={GitDiff}>
                  {items(path)}
                </SampleMenu>
                <SampleMenu label={words.file}>{items(path)}</SampleMenu>
              </li>
            ))}
          </ul>
        }
      />
    </>
  );
}

function PopOutCase({ words }: { words: Words }) {
  const [out, setOut] = useState(true);
  const frame = useRef<HTMLDivElement>(null);
  if (!out)
    return (
      <SampleChat
        words={words}
        header={
          <SampleMenu label={words.menu}>
            <PopOutItem onPopOut={() => setOut(true)} />
          </SampleMenu>
        }
      />
    );
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-4 lg:flex-row">
      <div className="flex min-w-0 flex-1 p-4">
        <PoppedOutNotice
          onReturn={() => setOut(false)}
          onShow={() => frame.current?.focus({ preventScroll: false })}
        />
      </div>
      <div
        ref={frame}
        tabIndex={-1}
        className="m-4 h-[34rem] shrink-0 border border-border shadow-xl outline-none focus:border-primary lg:w-[26rem]"
      >
        <PopOutWindow title={words.title} onReturn={() => setOut(false)}>
          <SampleChat words={words} />
        </PopOutWindow>
      </div>
    </div>
  );
}

const ORIGIN = "https://example.test";

function LinksCase({ words }: { words: Words }) {
  const [draft, setDraft] = useState(words.draft);
  const [linked, setLinked] = useState<LinkedPrompt | null>(null);
  const [open, setOpen] = useState(false);
  const [error, setError] = useState<PromptLinkError | null>(null);
  const [note, setNote] = useState(false);
  const context = { repo: "acme/shop", cli: "Codex", model: "GPT-5.5" };
  const follow = (search: string) => {
    const found = readPromptLink(search);
    if (!found.ok) return setError(found.error);
    setLinked(found.prompt);
    setOpen(true);
  };
  return (
    <>
      <div className="flex flex-wrap gap-2 border-b border-border/40 px-4 py-1.5">
        <Button
          type="button"
          variant="ghost"
          size="sm"
          data-sample="link"
          onClick={() =>
            follow(new URL(makePromptLink(ORIGIN, `${words.linked}\u200B\u200B`, context)!).search)
          }
        >
          <LinkSimple aria-hidden="true" />
          {words.useLink}
        </Button>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          data-sample="broken"
          onClick={() => follow("?prompt=%E2%80%8B")}
        >
          <LinkSimple aria-hidden="true" />
          {words.longLink}
        </Button>
      </div>
      <SampleChat
        words={words}
        draft={draft}
        onDraft={(next) => {
          setDraft(next);
          if (!next) setNote(false);
        }}
        aboveComposer={note && <PromptLinkNote onDismiss={() => setNote(false)} />}
        barStart={
          <AddMenu words={words}>
            <CopyPromptLinkItems
              origin={ORIGIN}
              prompt={draft}
              context={context}
              onCopy={() => toast(words.linkCopied)}
            />
          </AddMenu>
        }
      />
      {linked && (
        <PromptLinkDialog
          open={open}
          prompt={linked}
          hasDraft={draft.trim() !== ""}
          onOpenChange={setOpen}
          onUse={() => {
            setDraft(linked.text);
            setNote(true);
            setOpen(false);
          }}
        />
      )}
      <PromptLinkErrorDialog error={error} onClose={() => setError(null)} />
    </>
  );
}

function HelpCase({ words }: { words: Words }) {
  const [kind, setKind] = useState<HelpKind | null>(null);
  const [send, setSend] = useState<SendState>({ status: "idle" });
  const [fails, setFails] = useState<"no" | "yes">("no");
  const [searching, setSearching] = useState(false);
  const [query, setQuery] = useState("");
  const open = (next: HelpKind) => {
    setSearching(false);
    setSend({ status: "idle" });
    setKind(next);
  };
  const found = helpEntries().filter((entry) =>
    [entry.label, ...entry.keywords].some((word) =>
      word.toLowerCase().includes(query.trim().toLowerCase()),
    ),
  );
  return (
    <>
      <SampleSwitch
        label={words.sendFails}
        value={fails}
        options={[
          { value: "no", label: words.no },
          { value: "yes", label: words.yes },
        ]}
        onChange={setFails}
      />
      <SampleChat
        words={words}
        header={
          <>
            <span className="flex-1" />
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              aria-label={words.search}
              onClick={() => setSearching(true)}
            >
              <MagnifyingGlass className="size-4" aria-hidden="true" />
            </Button>
            <SampleMenu label={words.help} icon={Info}>
              <HelpItems onOpen={open} />
            </SampleMenu>
          </>
        }
      />
      <Dialog open={searching} onOpenChange={setSearching}>
        <DialogContent className="gap-0 p-0" showCloseButton={false}>
          <DialogTitle className="sr-only">{words.search}</DialogTitle>
          <input
            autoFocus
            dir="auto"
            value={query}
            aria-label={words.search}
            placeholder={words.search}
            className="h-11 w-full border-b border-border/40 bg-transparent px-4 text-start text-sm outline-none"
            onChange={(event) => setQuery(event.target.value)}
          />
          <div className="min-h-24 p-2">
            <p className="px-2 pt-1 pb-1 text-xs text-muted-foreground">{words.actions}</p>
            {found.map(({ kind: next, label, description, icon: Icon }) => (
              <button
                key={next}
                type="button"
                className="flex min-h-11 w-full cursor-pointer items-center gap-2.5 px-2 text-start text-[0.8125rem] hover:bg-accent lg:min-h-8"
                onClick={() => open(next)}
              >
                <Icon className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
                <span className="shrink-0">{label}</span>
                <span className="min-w-0 truncate text-muted-foreground">{description}</span>
              </button>
            ))}
          </div>
        </DialogContent>
      </Dialog>
      <HelpDialog
        kind={kind}
        send={send}
        attachments={[
          {
            id: "version",
            label: words.attVersion,
            content: "Skynet 1.8.0\nmacOS 27.2, Apple silicon",
            included: true,
          },
          {
            id: "log",
            label: words.attLog,
            content:
              "10:42:07 warn  preview: page did not answer in 10 s\n10:42:09 error preview: connection closed\n10:42:09 info  preview: try 2 of 3",
            included: true,
          },
          {
            id: "chat",
            label: words.attChat,
            content: `${words.ask}\n\n${words.reply}`,
            included: false,
          },
        ]}
        onOpenChange={(next) => !next && setKind(null)}
        onSubmit={(next) => {
          setSend({ status: "sending" });
          setTimeout(() => {
            if (fails === "yes") {
              setSend({ status: "failed", reason: words.failReason });
              setFails("no");
            } else if (next === "agent") {
              setKind(null);
              toast(words.started);
            } else setSend({ status: "sent", reference: "FB-2417" });
          }, 1200);
        }}
      />
    </>
  );
}

/** A drawn window in place of a picture of the screen. */
const drawn = (accent: string, columns: number) =>
  `data:image/svg+xml,${encodeURIComponent(
    `<svg xmlns="http://www.w3.org/2000/svg" width="640" height="360"><rect width="640" height="360" fill="#f4f4f5"/><rect width="640" height="36" fill="#d4d4d8"/><circle cx="20" cy="18" r="6" fill="#a1a1aa"/><circle cx="40" cy="18" r="6" fill="#a1a1aa"/><circle cx="60" cy="18" r="6" fill="#a1a1aa"/>${Array.from(
      { length: columns },
      (_, n) => {
        const width = 600 / columns - 12;
        const x = 20 + n * (600 / columns);
        return `<rect x="${x}" y="60" width="${width}" height="90" fill="${accent}"/>${[170, 194, 218, 242, 266].map((y, line) => `<rect x="${x}" y="${y}" width="${width * (1 - (line % 3) * 0.2)}" height="10" fill="#a1a1aa"/>`).join("")}`;
      },
    ).join("")}</svg>`,
  )}`;

const WINDOWS = [
  {
    id: "browser",
    app: "Safari",
    title: "Checkout – localhost:3000",
    preview: drawn("#60a5fa", 3),
  },
  { id: "design", app: "Preview", title: "cart-empty.png", preview: drawn("#f59e0b", 1) },
  { id: "terminal", app: "Terminal", title: "shop – npm test", preview: drawn("#3f3f46", 2) },
  {
    id: "notes",
    app: "Notes",
    title: "Release checklist for the new checkout page",
    preview: null,
  },
];

type Permission = "granted" | "missing" | "restart";

function SnapCase({ words }: { words: Words }) {
  const [permission, setPermission] = useState<Permission>("granted");
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [items, setItems] = useState<MediaAttachment[]>([]);
  const source: SnapSource =
    permission === "missing"
      ? { status: "no-permission" }
      : permission === "restart"
        ? { status: "needs-restart" }
        : loading
          ? { status: "loading" }
          : { status: "ready", windows: WINDOWS };
  return (
    <>
      <SampleSwitch
        label={words.permission}
        value={permission}
        options={(["granted", "missing", "restart"] as const).map((value) => ({
          value,
          label: words[value],
        }))}
        onChange={setPermission}
      />
      <SampleChat
        words={words}
        media={{ items, onRemove: (id) => setItems(items.filter((item) => item.id !== id)) }}
        barStart={
          <AddMenu words={words}>
            <SnapShotItem
              shortcut={DEFAULT_SHORTCUT}
              onOpen={() => {
                setOpen(true);
                setLoading(true);
                setTimeout(() => setLoading(false), 900);
              }}
            />
          </AddMenu>
        }
      />
      <SnapShotDialog
        open={open}
        source={source}
        onOpenChange={setOpen}
        onOpenPermission={() => setPermission("restart")}
        onRestart={() => {
          setPermission("granted");
          setOpen(false);
        }}
        onCapture={(target) => {
          const window =
            target.kind === "window" ? WINDOWS.find((item) => item.id === target.id) : null;
          setItems([
            ...items,
            {
              id: `${target.kind}-${items.length}-${window?.id}`,
              name: `${window?.app ?? words.areaName}.png`,
              kind: "image",
              url: window?.preview ?? drawn("#34d399", 4),
              width: 640,
              height: 360,
            },
          ]);
          setOpen(false);
        }}
      />
    </>
  );
}

function ReadCase({ words }: { words: Words }) {
  const [state, setState] = useState<ReadState>("idle");
  const [speed, setSpeed] = useState<ReadSpeed>(1);
  const reply = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (state !== "loading" && state !== "playing") return;
    const timer = setTimeout(
      () => setState(state === "loading" ? "playing" : "idle"),
      state === "loading" ? 1500 : 20_000 / speed,
    );
    return () => clearTimeout(timer);
  }, [state, speed]);
  return (
    <SampleChat
      words={words}
      afterReply={
        <div ref={reply} className="mt-2">
          <ReadAloudButton
            state={state}
            onStart={() => setState("loading")}
            onResume={() => setState("playing")}
            onStop={() => setState("idle")}
          />
        </div>
      }
      aboveComposer={
        state !== "idle" && (
          <ReadAloudBar
            state={state}
            speed={speed}
            onPauseChange={(paused) => setState(paused ? "paused" : "playing")}
            onSpeed={setSpeed}
            onJump={() => reply.current?.scrollIntoView({ block: "center", behavior: "smooth" })}
            onStop={() => setState("idle")}
          />
        )
      }
    />
  );
}

function SettingsCase({ words }: { words: Words }) {
  const [list, setList] = useState(EDITORS);
  const [snap, setSnap] = useState<SnapSettings>({
    enabled: true,
    shortcut: DEFAULT_SHORTCUT,
    sound: "whoosh",
  });
  const [permission, setPermission] = useState<"ready" | "no-permission">("no-permission");
  const [read, setRead] = useState<ReadAloudSettingsValue>({
    enabled: true,
    voice: null,
    speed: 1,
    skipCode: true,
  });
  const [sampling, setSampling] = useState(false);
  useEffect(() => {
    if (!sampling) return;
    const timer = setTimeout(() => setSampling(false), 3000);
    return () => clearTimeout(timer);
  }, [sampling]);
  // The Search command of the app holds Command+K.
  const [takenBy] = useState(() => (keys: string) => (keys === "Meta+KeyK" ? words.search : null));
  return (
    <div className="mx-auto flex w-full max-w-2xl flex-col gap-10 px-4 py-8 sm:px-6">
      <section aria-labelledby="sample-chat-tab" className="flex flex-col">
        <SettingsHeading icon={ChatsCircle} id="sample-chat-tab">
          {words.chatTab}
        </SettingsHeading>
        <SnapShotSettings
          settings={snap}
          source={permission}
          takenBy={takenBy}
          onChange={(change) => setSnap((now) => ({ ...now, ...change }))}
          onOpenPermission={() => setPermission("ready")}
        />
        <ReadAloudSettings
          settings={read}
          voices={[
            { id: "samantha", name: "Samantha (English)" },
            { id: "carmit", name: words.voice },
          ]}
          sampling={sampling}
          onChange={(change) => setRead((now) => ({ ...now, ...change }))}
          onSample={setSampling}
        />
      </section>
      <section aria-labelledby="sample-code-tab" className="flex flex-col">
        <SettingsHeading icon={Code} id="sample-code-tab">
          {words.codeTab}
        </SettingsHeading>
        <EditorSetting list={list} onChoose={(chosen) => setList({ ...list, chosen })} />
      </section>
    </div>
  );
}
