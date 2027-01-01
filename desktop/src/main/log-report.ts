import fs from "node:fs";
import path from "node:path";

/** The log that holds the output of each startup step, after desktop.log. */
const STEP_LOGS: Record<string, string> = {
  sandbox: "sandbox-build.log",
  python: "migrate.log",
  migrations: "migrate.log",
  api: "api.log",
  frontend: "frontend.log",
};

const TAIL_BYTES = 24 * 1024;
const TAIL_LINES = 80;

/** Read the last lines of a log without loading the whole file; api.log can be hundreds of MB. */
export function tailLines(file: string, maxLines = TAIL_LINES, maxBytes = TAIL_BYTES): string[] {
  let fd: number;
  try {
    fd = fs.openSync(file, "r");
  } catch {
    return [];
  }
  try {
    const size = fs.fstatSync(fd).size;
    const length = Math.min(size, maxBytes);
    const buf = Buffer.alloc(length);
    fs.readSync(fd, buf, 0, length, size - length);
    const lines = buf.toString("utf8").split(/\r?\n/);
    // The first line is cut when the read starts in the middle of the file.
    if (length < size) lines.shift();
    while (lines.length && lines[lines.length - 1] === "") lines.pop();
    return lines.slice(-maxLines);
  } finally {
    fs.closeSync(fd);
  }
}

// A name that says the value is a secret, then "=" or ":", for NAME=value pairs. The secret word
// must end the name or come before "_", so KeyError and keyboard keep their values.
// A long line must not take quadratic time in the main process: each open repeat has an upper bound,
// or its pattern cannot start again inside the run that the repeat scans.
const SECRET_NAME =
  String.raw`\b([A-Za-z0-9_]{0,64}(?:key|token|secret|password|passwd|cookie)` +
  String.raw`(?:s|_[A-Za-z0-9_]{0,64})?["']?\s*[=:]\s*)`;
// A quoted value ends at its closing quote, or at the line end when the quote never closes.
const QUOTED_SECRET = new RegExp(String.raw`${SECRET_NAME}(["'])(?:\\.|\\$|(?!\2)[^\\\r\n])*(?:\2|$)`, "gim");
const BARE_SECRET = new RegExp(`${SECRET_NAME}[^\\s"',}]+`, "gi");
// Token shapes that carry no name: Anthropic and OpenAI keys, GitHub tokens, JWTs, Slack tokens.
// A token starts only after a character that is not a word character or "-" (\b also matches after "-").
// The repeats stay open, so a long token is masked to its end.
const TOKEN_SHAPES = new RegExp(
  String.raw`(?<![\w-])(?:sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{20,}` +
    String.raw`|eyJ[\w-]+\.[\w-]+\.[\w-]+|xox[abposr]-[\w-]{8,})`,
  "g",
);

/**
 * Mask secrets and personal data the logs can hold: URL passwords, header values of
 * Cookie and Authorization, known token shapes, URL query values, secret-named values
 * (a quoted value up to its closing quote) and email addresses.
 * The user pastes the report into an agent, so it must not carry them.
 */
export function redact(text: string): string {
  return text
    // The user part may be empty (redis://:PW@host); the password may hold "@", so it ends at the last one.
    .replace(/(\b[a-z][a-z0-9+.-]{0,31}:\/\/[^\s:/@]{0,256}:)[^\s/]{1,256}@/gi, "$1***@")
    // A quoted header name ({'Authorization': ...}) counts too; the rest of the line is masked.
    .replace(/\b((?:set-)?cookie|(?:proxy-)?authorization)(["']?\s*:\s*)[^\r\n]*/gi, "$1$2***")
    .replace(/\b(bearer\s+)[A-Za-z0-9._~+/=-]{8,}/gi, "$1***")
    .replace(TOKEN_SHAPES, "***")
    .replace(/([?&][^=&?\s#]{1,128}=)[^&\s#]+/g, "$1***")
    .replace(QUOTED_SECRET, "$1$2***$2")
    .replace(BARE_SECRET, "$1***")
    .replace(/[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){0,8}\.[A-Za-z]{2,24}/g, "***@***");
}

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

export interface ReportInput {
  logsDir: string;
  /** The user's home folder, which the report shows as "~". */
  home: string;
  version: string;
  platform: string;
  step?: string;
  error?: string;
}

/** Build the text the "Copy logs" button puts on the clipboard, ready to paste into a coding agent. */
export function buildLogReport(input: ReportInput): string {
  const logs = ["desktop.log"];
  // Only the app's own Postgres server writes a log file; on a Mac it runs in a container.
  const stepLog = input.step === "postgres" && /^(win32|linux)/.test(input.platform) ? "postgres.log" : input.step ? STEP_LOGS[input.step] : undefined;
  if (stepLog) logs.push(stepLog);
  const sections = logs.map((name) => {
    let lines = tailLines(path.join(input.logsDir, name));
    // A PANIC always writes its statement, which can hold the user's data. A tab starts each further line of an entry.
    if (name === "postgres.log") lines = lines.filter((line) => !/^\t|\bSTATEMENT: /.test(line));
    const body = lines.length ? lines.join("\n") : "(empty or missing)";
    return `--- ${name} (last ${lines.length} lines) ---\n${body}`;
  });
  const report = [
    "The Skynet desktop app could not start. Find the cause and tell me how to fix it.",
    "",
    `App: Skynet desktop ${input.version}`,
    `Platform: ${input.platform}`,
    `Failed step: ${input.step ?? "unknown"}`,
    `Error: ${input.error ?? "none reported"}`,
    `Logs folder: ${input.logsDir}`,
    "",
    ...sections,
  ].join("\n");
  return hideHome(redact(report), input.home);
}
