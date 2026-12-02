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

/**
 * Mask secrets the logs can hold: URL passwords, bearer tokens and
 * NAME=value pairs whose name says key, token, secret or password.
 * The user pastes the report into an agent, so it must not carry them.
 */
export function redact(text: string): string {
  return text
    .replace(/(\b[a-z][a-z0-9+.-]*:\/\/[^\s:/@]+:)[^\s@/]+@/gi, "$1***@")
    .replace(/\b(bearer\s+)[A-Za-z0-9._~+/=-]{8,}/gi, "$1***")
    .replace(/\b([A-Za-z0-9_]*(?:key|token|secret|password|passwd|cookie)[A-Za-z0-9_]*["']?\s*[=:]\s*["']?)[^\s"',}]+/gi, "$1***");
}

export interface ReportInput {
  logsDir: string;
  version: string;
  platform: string;
  step?: string;
  error?: string;
}

/** Build the text the "Copy logs" button puts on the clipboard, ready to paste into a coding agent. */
export function buildLogReport(input: ReportInput): string {
  const logs = ["desktop.log"];
  const stepLog = input.step ? STEP_LOGS[input.step] : undefined;
  if (stepLog) logs.push(stepLog);
  const sections = logs.map((name) => {
    const lines = tailLines(path.join(input.logsDir, name));
    return [`--- ${name} (last ${lines.length} lines) ---`, lines.length ? lines.join("\n") : "(empty or missing)"].join("\n");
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
  return redact(report);
}
