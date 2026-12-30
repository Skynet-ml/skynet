import path from "node:path";
import { redact, tailLines } from "./log-report";

/** The logs that say what the running app did. The startup logs belong to the sign-in window's own report. */
const LOGS = ["desktop.log", "api.log", "frontend.log"];
const LINES_PER_LOG = 60;
const LOG_BYTES = 16 * 1024;
const MAX_TEXT = 200_000;

/** What the help dialog shows and, when the user keeps it, sends. */
export type HelpDetails = { version: string; system: string; log: string };

const escaped = (text: string): string => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/** Replace each home folder with "~", also in a URL and in a folder name that an agent makes from a path. */
export function hideHome(text: string, home: string): string {
  const names = home.split(/[\\/]+/).filter(Boolean);
  // This user's own home, which can be on another disk, then every other home that a log can name.
  const own = names.length > 1 ? new RegExp(`(?:[\\\\/]|%2F|%5C)?${names.map(escaped).join("(?:[\\\\/]+|%2F|%5C|-)")}(?![\\w])`, "gi") : null;
  return (own ? text.replace(own, "~") : text)
    .replace(/(?:[a-z]:)?[\\/]+(?:Users|home)[\\/]+(?!Shared\b)[^\\/\s"'`:;,<>()[\]{}|]+/gi, "~")
    .replace(/%2F(?:Users|home)%2F(?!Shared\b)[^%\s"'&]+/gi, "~");
}

/** Text without secrets, tokens, email addresses and home paths. Runs before the user sees the text. */
export function cleanForHelp(text: string, home: string): string {
  return hideHome(redact(text.slice(0, MAX_TEXT)), home);
}

/** The app version, the system and the last lines of the app's logs, already clean. */
export function helpDetails(input: { logsDir: string; version: string; system: string; home: string }): HelpDetails {
  const sections = LOGS.flatMap((name) => {
    const lines = tailLines(path.join(input.logsDir, name), LINES_PER_LOG, LOG_BYTES);
    return lines.length ? [`--- ${name} ---\n${lines.join("\n")}`] : [];
  });
  return { version: input.version, system: input.system, log: cleanForHelp(sections.join("\n\n"), input.home) };
}
