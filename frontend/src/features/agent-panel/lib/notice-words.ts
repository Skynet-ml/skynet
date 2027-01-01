import { msg } from "@/shared/lib/messages";

/** The words of Skynet's own notices, which come with no text, by kind. */
export function noticeWords(): Record<string, string> {
  return {
    compaction: msg("agent.cli.compacted"),
    wakes_paused: msg("agent.subagent.wakes_paused"),
    session_restarted: msg("agent.cli.session_restarted"),
    approval_ended: msg("agent.cli.approval_ended"),
  };
}
