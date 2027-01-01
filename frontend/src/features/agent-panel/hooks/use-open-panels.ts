import * as React from "react";
import { openPaneTab, PANE_TAB_OPEN_EVENT } from "@/features/artifacts";
import { engineCall, keepEngineWatch } from "@/features/local-engine";
import { useChatFamily } from "@/features/local-engine/chats";
import type { ChatSnapshot, FamilyStatus, LinkedPullRequest } from "@/features/local-engine/types";
import { WORKSPACE_AREAS } from "@/shared/lib/area-focus";
import { pullBase } from "@/shared/lib/pull-links";
import type { ChangesToggle } from "./use-wizard-state";

const PANE = `[data-workspace-area="${WORKSPACE_AREAS.pane["data-workspace-area"]}"]`;
const ACTIVE: readonly FamilyStatus[] = ["queued", "running", "waiting"];
// The engine saves the files of a turn a moment after the turn ends.
const READS = 6;
const READ_WAIT_MS = 1_000;

const STORE = "chatPanelOffers";
const MAX_CHATS = 200;

/** Notes the ids as offered to the chat, for later visits and starts too, and gives those that are new. */
function newOffers(chat: string, ids: readonly string[]): string[] {
  const offers = new Map<string, string[]>(readOffers());
  const seen = offers.get(chat) ?? [];
  const fresh = ids.filter((id) => !seen.includes(id));
  if (fresh.length) {
    offers.delete(chat);
    offers.set(chat, [...seen, ...fresh]);
    try {
      localStorage.setItem(STORE, JSON.stringify([...offers].slice(-MAX_CHATS)));
    } catch {
      // Without storage a later visit offers the same panel again.
    }
  }
  return fresh;
}

function readOffers(): Array<[string, string[]]> {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(STORE) ?? "[]");
    return Array.isArray(saved) ? saved : [];
  } catch {
    return [];
  }
}

/** The pull request that each chat worked on when the pane last looked. */
const currentPulls = new Map<string, string>();

/** The last turn when it completed with a large change; null while the engine still saves its files. */
function largeTurn({ messages, checkpoints, activeTurnId }: ChatSnapshot): string | false | null {
  if (activeTurnId) return null;
  const turn = messages.findLast((message) => message.role === "assistant");
  if (!turn?.turnId || !turn.frames.some((frame) => frame.event === "done")) return false;
  const saved = checkpoints.filter((checkpoint) => checkpoint.turnId === turn.turnId);
  if (!saved.length) return null;
  const files = saved.flatMap((checkpoint) => (checkpoint.ready ? checkpoint.files : []));
  const lines = files.reduce((sum, file) => sum + file.additions + file.deletions, 0);
  return (files.length >= 3 || lines >= 50) && turn.turnId;
}

/**
 * Opens the side pane when a chat has something new to look at: first its agents, then a linked pull
 * request, then the changes of a turn that ended. The user's own choice in the pane wins until the next turn.
 * An open pull request tab follows the chat to its next pull request, also when `offers` is off.
 *
 * Args:
 *   chatId: The engine's chat; null turns this off.
 *   offers: The user lets panels open by themselves.
 *   working: True while a turn runs.
 *   pane: The pane's state; null where the page has no side pane.
 */
export function useOpenPanels(
  chatId: string | null,
  offers: boolean,
  working: boolean,
  pane: ChangesToggle | null,
): void {
  const chat = pane ? chatId : null;
  const paneOpen = pane?.open ?? false;
  const { family } = useChatFamily(chat);
  const [linked, setLinked] = React.useState<{ chat: string; links: readonly LinkedPullRequest[] } | null>(null);
  // The engine holds the chat once it knows its family.
  const held = family !== null;
  React.useEffect(
    () =>
      chat === null || !held
        ? undefined
        : keepEngineWatch<readonly LinkedPullRequest[]>(
            "pullRequests",
            "watchLinks",
            [chat],
            (links) => setLinked({ chat, links }),
            () => {},
          ),
    [chat, held],
  );
  const links = linked?.chat === chat ? linked.links : null;

  const chosen = React.useRef(false);
  const mine = React.useRef(false);
  const open = React.useCallback((tab: Parameters<typeof openPaneTab>[0]) => {
    mine.current = true;
    const shown = openPaneTab(tab);
    mine.current = false;
    return shown;
  }, []);
  const userChose = React.useCallback(() => chosen.current || !!document.activeElement?.closest(PANE), []);
  React.useEffect(() => {
    if (chat === null) return;
    const used = (e: Event) => {
      if (e.target instanceof Element && e.target.closest(PANE)) chosen.current = true;
    };
    const asked = () => {
      if (!mine.current) chosen.current = true;
    };
    document.addEventListener("pointerdown", used, true);
    document.addEventListener("keydown", used, true);
    window.addEventListener(PANE_TAB_OPEN_EVENT, asked);
    return () => {
      document.removeEventListener("pointerdown", used, true);
      document.removeEventListener("keydown", used, true);
      window.removeEventListener(PANE_TAB_OPEN_EVENT, asked);
    };
  }, [chat]);

  const last = React.useRef({ chat, working, paneOpen });
  React.useEffect(() => {
    const before = last.current;
    last.current = { chat, working, paneOpen };
    if (before.chat !== chat || (working && !before.working)) chosen.current = false;
    // Every opening goes through the tab event, so only a close is new here.
    else if (before.paneOpen && !paneOpen) chosen.current = true;
  }, [chat, working, paneOpen]);

  const current = links?.find((link) => link.current)?.url;
  React.useEffect(() => {
    // Without a link, as during a load, the last one stays.
    if (chat === null || !current) return;
    const before = currentPulls.get(chat);
    currentPulls.set(chat, current);
    if (!before || before === current || !paneOpen || userChose()) return;
    const follows = pullBase(before) ?? before;
    // The tab now shows this pull request, so it is no longer new.
    if (open({ kind: "pull-request", ref: current, preview: false, follows })) newOffers(chat, [current]);
  }, [chat, current, paneOpen, open, userChose]);

  const agents = React.useMemo(
    () => family?.members.filter(({ relation }) => relation === "subagent" || relation === "delegated") ?? null,
    [family],
  );
  const active = agents?.some(({ status }) => ACTIVE.includes(status)) ?? false;
  React.useEffect(() => {
    if (!offers || chat === null || !agents || !links) return;
    if (agents.length && (active || !links.length)) {
      const fresh = newOffers(chat, agents.map((agent) => agent.chatId));
      // A new agent at work opens a pane that the user closed, but takes no open tab away.
      const reopens = !paneOpen && agents.some((agent) => fresh.includes(agent.chatId) && ACTIVE.includes(agent.status));
      if (fresh.length && (!userChose() || reopens)) open({ kind: "subagents", ref: null, preview: false, offered: paneOpen });
    } else if (links.length) {
      const [pull] = newOffers(chat, links.map((link) => link.url));
      if (pull && !userChose())
        open(
          links.length > 1
            ? { kind: "pull-requests", ref: null, preview: false }
            : { kind: "pull-request", ref: pull, preview: false },
        );
    }
  }, [offers, chat, agents, links, active, paneOpen, open, userChose]);

  const quiet = offers && !working && agents !== null && !active && links?.length === 0;
  React.useEffect(() => {
    if (chat === null || !quiet) return;
    let gone = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const read = async (left: number) => {
      const turn = await engineCall<ChatSnapshot>("threads", "get", chat).then(largeTurn, () => null);
      if (gone) return;
      if (turn === null) {
        if (left > 1) timer = setTimeout(() => void read(left - 1), READ_WAIT_MS);
      } else if (turn && newOffers(chat, [turn]).length && !userChose()) {
        open({ kind: "changes", ref: null, preview: false });
      }
    };
    void read(READS);
    return () => {
      gone = true;
      clearTimeout(timer);
    };
  }, [chat, quiet, open, userChose]);
}
