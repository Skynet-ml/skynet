import { toast } from "react-toastify";
import { engineCall, type EngineError } from "@/features/local-engine";
import { knownEngineChat, noteEngineChat } from "@/features/local-engine/chats";
import type { ChatSummary } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import type { OrganiseActions } from "./types";

/** Calls the engine, then shows the change at once. The engine's next list confirms it. */
async function run(
  id: string,
  method: string,
  args: readonly unknown[],
  change: (chat: ChatSummary) => Partial<ChatSummary>,
  refused: () => string = () => msg("organise_chats.change_failed"),
): Promise<void> {
  try {
    await engineCall("organise", method, id, ...args);
  } catch (error) {
    toast.error(
      (error as EngineError).code === "refused" ? refused() : msg("organise_chats.change_failed"),
    );
    return;
  }
  const chat = knownEngineChat(id);
  if (chat) noteEngineChat({ ...chat, ...change(chat) });
}

export const organiseInEngine: OrganiseActions = {
  setDone: (id, done) =>
    // The engine also takes the pin and the snooze from a done chat.
    void run(
      id,
      "setDone",
      [done],
      () => (done ? { done, pinned: false, wakesAt: null } : { done }),
      () => msg("organise_chats.done_refused"),
    ),
  setAutoDone: (id, on) => void run(id, "setAutoDone", [on], () => ({ autoDone: on })),
  snooze: (id, until) =>
    void run(
      id,
      "snooze",
      until === null ? [] : [until],
      () => ({ wakesAt: until }),
      () => msg("organise_chats.snooze_refused"),
    ),
  setGroup: (id, group) =>
    void run(id, "setGroup", group === null ? [] : [group.trim()], () => ({
      group: group === null ? null : group.trim(),
    })),
  toggleTag: (id, tag) => {
    const name = tag.trim();
    const tagged = !(knownEngineChat(id)?.tags ?? []).includes(name);
    void run(id, "setTag", [name, tagged], ({ tags = [] }) => ({
      tags: tagged ? [...tags, name] : tags.filter((other) => other !== name),
    }));
  },
};
