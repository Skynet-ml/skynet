import { formatMsg } from "@/shared/lib/messages";

/** T3 Code's text for the time of a step: "340ms", "3.4s", "12s", "1m 5s", "2h 3m". */
export function stepTime(ms: number): string {
  if (ms < 1_000) return formatMsg("chat_details.milliseconds", { ms: Math.max(1, Math.round(ms)) });
  if (ms < 10_000) return formatMsg("agent.elapsed.seconds", { seconds: Math.round(ms / 100) / 10 });
  const seconds = Math.round(ms / 1_000);
  if (seconds < 60) return formatMsg("agent.elapsed.seconds", { seconds });
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return formatMsg("agent.elapsed.minutes", { minutes, seconds: seconds % 60 });
  return formatMsg("agent.elapsed.hours", { hours: Math.floor(minutes / 60), minutes: minutes % 60 });
}
