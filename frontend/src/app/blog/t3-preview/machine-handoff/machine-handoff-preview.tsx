"use client";

import { useEffect, useRef, useState } from "react";
import { Popover as PopoverPrimitive } from "radix-ui";
import { toast } from "react-toastify";

import { useToolNames } from "@/features/agent-panel";
import {
  HandoffMenuItem,
  HandoffStatus,
  MoveChatDialog,
  type Handoff,
  type HandoffContents,
  type Machine,
} from "@/features/machine-handoff";
import { SidebarModeToggle } from "@/features/sidebar";
import type { ScreenTexts } from "@/shared/lib/screen-texts";
import { cn } from "@/shared/lib/utils";
import { AgentThread, ChatTranscript, Composer, type AgentMessage } from "@/shared/ui/agent";
import {
  COMPACT_POPOVER_ICON_CLASS,
  COMPACT_POPOVER_ITEM_CLASS,
  COMPACT_POPOVER_PANEL_CLASS,
  moveByMenuKeys,
} from "@/shared/ui/compact-popover-menu";
import { Archive, DotsThree, PencilSimple } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { PreviewFrame, type PreviewState } from "../preview-frame";
import samples from "./machine-handoff-sample.json";

const CONTENTS: HandoffContents = {
  messages: 24,
  code: { branch: "fix/empty-cart", commitsNotPushed: 1, filesNotCommitted: 3 },
};
const LONG_CONTENTS: HandoffContents = {
  messages: 1840,
  code: {
    branch: "feature/empty-cart-page-with-a-short-text-and-a-button-to-the-shop",
    commitsNotPushed: 26,
    filesNotCommitted: 148,
  },
};

export function MachineHandoffPreview({ texts }: { texts: ScreenTexts }) {
  return (
    <PreviewFrame
      texts={texts}
      states={["ready", "loading", "failed", "empty", "long"]}
      cases={[
        { value: "menu", label: { en: samples.en.menu_case, he: samples.he.menu_case } },
        { value: "waiting", label: { en: samples.en.waiting, he: samples.he.waiting } },
        { value: "moving", label: { en: samples.en.moving, he: samples.he.moving } },
        { value: "moved", label: { en: samples.en.moved, he: samples.he.moved } },
        { value: "failed", label: { en: samples.en.failed, he: samples.he.failed } },
      ]}
    >
      {({ state, current, he }) => <View state={state} current={current} he={he} />}
    </PreviewFrame>
  );
}

function firstHandoff(current: string, machine: string, reason: string): Handoff | null {
  if (current === "waiting" || current === "moved") return { phase: current, machine };
  if (current === "moving") return { phase: "moving", machine, startedAt: Date.now() };
  if (current === "failed") return { phase: "failed", machine, reason };
  return null;
}

function View({ state, current, he }: { state: PreviewState; current: string; he: boolean }) {
  const words = samples[he ? "he" : "en"];
  const long = state === "long";
  const names = long ? [words.long_computer, ...words.computers] : words.computers;
  const machines: Machine[] =
    state === "empty"
      ? []
      : names.map((name, at) => ({
          id: String(at),
          name,
          block: at === names.length - 1 ? "offline" : long && at === 2 ? "no_agent" : null,
          needsRepository: at === 1,
        }));
  const [load, setLoad] = useState<"loading" | "failed" | "ready">(
    state === "loading" || state === "failed" ? state : "ready",
  );
  // The states of the list show in the dialog, so it is open for them.
  const [open, setOpen] = useState(current === "menu" && state !== "ready");
  const [handoff, setHandoff] = useState(() => firstHandoff(current, names[0] ?? "", words.reason));
  const timers = useRef<Array<ReturnType<typeof setTimeout>>>([]);
  useEffect(() => {
    const all = timers.current;
    return () => all.forEach(clearTimeout);
  }, []);
  const later = (run: () => void, ms: number) => timers.current.push(setTimeout(run, ms));
  const move = (machine: string) => {
    setHandoff({ phase: "moving", machine, startedAt: Date.now() });
    later(() => setHandoff({ phase: "moved", machine }), 7000);
  };
  return (
    <div className="flex h-full min-h-0">
      <aside
        aria-label={words.chats}
        className={cn(
          "app-sidebar-rail relative h-full w-full shrink-0 flex-col overflow-hidden border-e border-sidebar-border/60 bg-sidebar pt-3 md:flex md:w-[291px]",
          handoff ? "hidden" : "flex",
        )}
      >
        <SidebarModeToggle mode="chats" onChange={() => undefined} className="mx-3" />
        <ul className="mt-4 flex flex-col gap-0.5 px-3">
          <li className="flex min-h-11 items-center gap-1 bg-accent/55 ps-3 pe-1 md:min-h-8">
            <span dir="auto" className="min-w-0 flex-1 truncate text-start text-sm">
              {words.chat}
            </span>
            <ChatMenu words={words} onMove={() => setOpen(true)} />
          </li>
          {words.others.map((name) => (
            <li key={name} className="flex min-h-11 items-center px-3 md:min-h-8">
              <span dir="auto" className="min-w-0 truncate text-sm text-muted-foreground">
                {name}
              </span>
            </li>
          ))}
        </ul>
      </aside>
      <section
        aria-label={words.chat}
        className={cn("min-h-0 min-w-0 flex-1 flex-col md:flex", handoff ? "flex" : "hidden")}
      >
        <Chat words={words} handoff={handoff} onHandoff={setHandoff} onMove={move} />
      </section>
      <MoveChatDialog
        open={open}
        onOpenChange={setOpen}
        load={load}
        machines={machines}
        contents={long ? LONG_CONTENTS : CONTENTS}
        working={long}
        onMove={({ name }) => (long ? setHandoff({ phase: "waiting", machine: name }) : move(name))}
        onRetry={() => {
          setLoad("loading");
          later(() => setLoad("ready"), 1200);
        }}
        onLinkComputer={() => toast.info(words.settings)}
      />
    </div>
  );
}

type Words = typeof samples.en;

/** The start of the real chat menu of the sidebar, with the new row in its place. */
function ChatMenu({ words, onMove }: { words: Words; onMove: () => void }) {
  return (
    <PopoverPrimitive.Root>
      <PopoverPrimitive.Trigger asChild>
        <Button
          variant="ghost"
          size="icon-xs"
          aria-label={words.options}
          className="max-md:size-11"
        >
          <DotsThree className="size-3.5" aria-hidden="true" />
        </Button>
      </PopoverPrimitive.Trigger>
      <PopoverPrimitive.Portal>
        <PopoverPrimitive.Content
          align="end"
          side="bottom"
          sideOffset={6}
          collisionPadding={8}
          className={COMPACT_POPOVER_PANEL_CLASS}
          onKeyDown={moveByMenuKeys}
        >
          <PopoverPrimitive.Close asChild>
            <button type="button" className={COMPACT_POPOVER_ITEM_CLASS}>
              <PencilSimple className={COMPACT_POPOVER_ICON_CLASS} aria-hidden="true" />
              <span className="flex-1 text-start">{words.rename}</span>
            </button>
          </PopoverPrimitive.Close>
          <PopoverPrimitive.Close asChild>
            <HandoffMenuItem onClick={onMove} />
          </PopoverPrimitive.Close>
          <PopoverPrimitive.Close asChild>
            <button type="button" className={COMPACT_POPOVER_ITEM_CLASS}>
              <Archive className={COMPACT_POPOVER_ICON_CLASS} aria-hidden="true" />
              <span className="flex-1 text-start">{words.archive}</span>
            </button>
          </PopoverPrimitive.Close>
        </PopoverPrimitive.Content>
      </PopoverPrimitive.Portal>
    </PopoverPrimitive.Root>
  );
}

function Chat({
  words,
  handoff,
  onHandoff,
  onMove,
}: {
  words: Words;
  handoff: Handoff | null;
  onHandoff: (next: Handoff | null) => void;
  onMove: (machine: string) => void;
}) {
  const toolNames = useToolNames(undefined);
  const [draft, setDraft] = useState("");
  const [messages, setMessages] = useState<AgentMessage[]>([
    { role: "user", content: words.ask },
    { role: "assistant", content: words.reply },
  ]);
  const closed = handoff?.phase === "moving" || handoff?.phase === "moved";
  return (
    <>
      <div className="flex min-h-0 flex-1 flex-col">
        <AgentThread
          streaming={false}
          isEmpty={false}
          emptyState={null}
          scrollDeps={[messages.length]}
        >
          <ChatTranscript
            toolNames={toolNames}
            messages={messages}
            streaming={false}
            editAndResend={() => false}
            editable={false}
          />
        </AgentThread>
      </div>
      {handoff && (
        <HandoffStatus
          handoff={handoff}
          onKeepHere={() => onHandoff(null)}
          onDismiss={() => onHandoff(null)}
          onRetry={() => onMove(handoff.machine)}
          onOpenThere={() => toast.info(words.opens)}
        />
      )}
      {!closed && (
        <Composer
          value={draft}
          onChange={setDraft}
          onSubmit={() => {
            setMessages((all) => [...all, { role: "user", content: draft }]);
            setDraft("");
            if (handoff?.phase === "failed") onHandoff(null);
          }}
          placeholder={words.placeholder}
          streaming={false}
          attachments={false}
          dictation={false}
        />
      )}
    </>
  );
}
