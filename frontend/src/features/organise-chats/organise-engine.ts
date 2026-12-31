import { toast } from "react-toastify";
import { engineCall, type EngineError } from "@/features/local-engine";
import { knownEngineChat, noteEngineChat } from "@/features/local-engine/chats";
import type { ChatSummary } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { offerUndo } from "@/shared/lib/undo-action";
import type { OrganiseActions } from "./types";

/** Calls the engine, then shows the change at once. The engine's next list confirms it. */
async function run(
  id: string,
  method: string,
  args: readonly unknown[],
  change: (chat: ChatSummary) => Partial<ChatSummary>,
  refused: () => string = () => msg("organise_chats.change_failed"),
): Promise<boolean> {
  try {
    await engineCall("organise", method, id, ...args);
  } catch (error) {
    toast.error(
      (error as EngineError).code === "refused" ? refused() : msg("organise_chats.change_failed"),
    );
    return false;
  }
  const chat = knownEngineChat(id);
  if (chat) noteEngineChat({ ...chat, ...change(chat) });
  return true;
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
    ).then((changed) => {
      if (changed && done) offerUndo(() => organiseInEngine.setDone(id, false));
    }),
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

/** Mark a chat as done, or as not done when it is. False: the engine does not know the chat. */
export function toggleDone(id: string): boolean {
  const chat = knownEngineChat(id);
  if (chat) organiseInEngine.setDone(id, !chat.done);
  return chat !== undefined;
}
