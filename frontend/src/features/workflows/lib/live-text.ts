import type { ChatUpdate } from "@/features/local-engine/types";

/** What the agent of a chat says now. */
export interface LiveText {
  /** Markdown; empty until the agent says something. */
  text: string;
  /** The agent used a tool after this text, so its next words start a new one. */
  ended: boolean;
}

/** Follows the updates of a chat. `last` is null before the first one. */
export function nextLiveText(last: LiveText | null, update: ChatUpdate): LiveText | null {
  if (update.type === "snapshot") {
    const said = update.snapshot.messages.findLast(({ role }) => role === "assistant");
    // The stored text of a turn is all its texts; its frames tell where the last one starts.
    return (said?.frames ?? []).reduce(
      (now, frame) => nextFrame(now, frame),
      { text: "", ended: false } as LiveText,
    );
  }
  return update.type === "frame" ? nextFrame(last ?? { text: "", ended: false }, update.frame) : last;
}

function nextFrame(last: LiveText, frame: Extract<ChatUpdate, { type: "frame" }>["frame"]): LiveText {
  if (frame.event === "tool_start" && !frame.data.parent_id) return { ...last, ended: true };
  if (frame.event !== "message_patch" || frame.data.parent_id) return last;
  const { chunk, replace = 0 } = frame.data;
  if (last.ended && !replace) return { text: chunk, ended: false };
  return { text: (replace ? last.text.slice(0, -replace) : last.text) + chunk, ended: false };
}
