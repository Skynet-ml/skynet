"use client";

import { useEffect, useState } from "react";

import {
  UpdateControl,
  UpdateSettings,
  type OpenChat,
  type UpdateChannel,
  type UpdateState,
} from "@/features/app-update";
import type { ScreenTexts } from "@/shared/lib/screen-texts";
import { ChatsCircle, UserCircle } from "@/shared/ui/icons";
import { PreviewFrame, type PreviewState } from "../preview-frame";
import sample from "./app-update-sample.json";

const VERSION = "1.43.0";
const TOTAL = 96_000_000;
const STARTS: Record<string, UpdateState> = {
  current: { kind: "current" },
  available: { kind: "available", version: VERSION },
  downloading: {
    kind: "downloading",
    version: VERSION,
    progress: { received: 38_000_000, total: TOTAL, secondsLeft: 70 },
  },
  ready: { kind: "ready", version: VERSION },
  quiet: { kind: "ready", version: VERSION },
  check: { kind: "failed", version: null, step: "check" },
  download: { kind: "failed", version: VERSION, step: "download" },
  install: { kind: "failed", version: VERSION, step: "install" },
};

export function AppUpdatePreview({ texts, now }: { texts: ScreenTexts; now: number }) {
  return (
    <PreviewFrame texts={texts} cases={sample.cases} states={["ready", "loading", "long"]}>
      {({ state, current, he }) => <Screen now={now} view={state} start={current} he={he} />}
    </PreviewFrame>
  );
}

function Screen({
  now,
  view,
  start,
  he,
}: {
  now: number;
  view: PreviewState;
  start: string;
  he: boolean;
}) {
  const words = sample[he ? "he" : "en"];
  const [state, setState] = useState<UpdateState>(STARTS[start] ?? { kind: "current" });
  const [channel, setChannel] = useState<UpdateChannel>("stable");
  const [checkedAt, setCheckedAt] = useState(() => new Date(now - 25 * 60_000).toISOString());
  const [installed, setInstalled] = useState("1.42.2");

  // The sample goes through the same steps as a real update, only faster.
  useEffect(() => {
    const later = (ms: number, next: () => void) => {
      const timer = window.setTimeout(next, ms);
      return () => window.clearTimeout(timer);
    };
    if (state.kind === "checking")
      return later(1200, () => {
        setCheckedAt(new Date().toISOString());
        setState(
          installed === VERSION ? { kind: "current" } : { kind: "available", version: VERSION },
        );
      });
    if (state.kind === "downloading" && start !== "downloading") {
      const received = state.progress?.received ?? 0;
      return later(250, () =>
        setState(
          received >= TOTAL
            ? { kind: "ready", version: VERSION }
            : {
                ...state,
                progress: {
                  received: Math.min(TOTAL, received + 8_000_000),
                  total: TOTAL,
                  secondsLeft: Math.ceil((TOTAL - received) / 32_000_000),
                },
              },
        ),
      );
    }
    if (state.kind === "installing")
      return later(1500, () => {
        setInstalled(VERSION);
        setState({ kind: "current" });
      });
    return undefined;
  }, [state, start, installed]);

  const titles = view === "long" ? [words.long, ...words.chats, ...words.chats] : words.chats;
  const chats: OpenChat[] =
    start === "ready" || start === "install"
      ? titles.slice(0, view === "long" ? 9 : 3).map((title, i) => ({
          id: String(i),
          title,
          state: i % 3 === 2 ? "waits" : "works",
        }))
      : [];
  const shared = {
    state,
    chats,
    notes: words.notes,
    actions: {
      check: () => setState({ kind: "checking" }),
      download: () => setState({ kind: "downloading", version: VERSION, progress: null }),
      restart: () => setState({ kind: "installing", version: VERSION }),
    },
  };
  return (
    <div className="flex min-h-full flex-col-reverse md:flex-row">
      <aside className="flex w-full shrink-0 flex-col border-sidebar-border/60 bg-sidebar max-md:border-t md:w-64 md:border-e">
        <ul className="flex-1 space-y-1 p-2 text-sm">
          {words.chats.map((title) => (
            <li key={title} className="flex items-center gap-2 px-2 py-1.5">
              <ChatsCircle className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
              <span className="truncate">{title}</span>
            </li>
          ))}
        </ul>
        <div className="flex items-center gap-1 border-t border-sidebar-border/60 px-2 py-2 text-sm">
          <span className="flex min-w-0 flex-1 items-center gap-2 px-2">
            <UserCircle className="size-5 shrink-0 text-muted-foreground" aria-hidden="true" />
            <span className="truncate">{words.account}</span>
          </span>
          <UpdateControl {...shared} />
        </div>
      </aside>
      <section className="min-w-0 flex-1 p-4 md:p-8">
        <div className="mx-auto max-w-2xl">
          <UpdateSettings
            {...shared}
            version={view === "loading" ? null : installed}
            checkedAt={checkedAt}
            channel={channel}
            onChannelChange={setChannel}
          />
        </div>
      </section>
    </div>
  );
}
