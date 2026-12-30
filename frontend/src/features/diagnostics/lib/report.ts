import type { DiagnosticsData } from "../types";

/** Takes out the parts of an error text that can name the user, a project or a secret. */
export function withoutPrivateData(text: string): string {
  return (
    text
      // First, and to the end of the line: a secret can hold spaces and marks.
      .replace(
        /\b(bearer|basic|[\w-]*(?:token|secret|password|passwd|cookie|credential|api[_-]?key|authorization)[\w-]*)["']?(?:\s*[=:]|[^\S\n]+\S)[^\n]*/gi,
        "$1 [secret]",
      )
      .replace(/\b[a-z][a-z0-9+.-]*:\/\/[^\s"'<>)]+/gi, "[url]")
      .replace(/[\w.+-]+@[\w-]+(\.[\w-]+)+/g, "[email]")
      // Quoted text goes whole: a path in quotes can hold spaces.
      .replace(/"[^"]*"|`[^`]*`|(?<![\p{L}\p{N}])'[^']*'/gu, "[text]")
      // A path can hold spaces, so it goes up to the next mark, with any words after it.
      .replace(
        /(^|[\s([{=:,])(~|[A-Za-z]:)?[\\/][^"'\n;,)\]}]+?(?=:\s|\s\[|["'\n;,)\]}]|$)/g,
        "$1[path]",
      )
      .replace(/\b\d{1,3}(\.\d{1,3}){3}\b/g, "[address]")
      .replace(/\b(sk|pk|ghp|gho|ghs|github_pat|xox[a-z]|AKIA)[-_]?[A-Za-z0-9_-]{8,}/g, "[secret]")
      .replace(/\b(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]{20,}\b/g, "[id]")
  );
}

/**
 * The report for support, always in English. Commands and log lines stay out:
 * they hold paths, prompts and arguments that no filter can clean for sure.
 */
export function reportText(data: DiagnosticsData): string {
  const megabytes = (bytes: number) => `${Math.round(bytes / 1024 ** 2)} MB`;
  const { service } = data;
  return [
    `Skynet ${service.version}`,
    `System: ${service.system}`,
    `Checked: ${data.checkedAt}`,
    `Service started: ${service.startedAt}`,
    "",
    `Processes: ${data.processes.length}`,
    ...data.processes.map(
      (item) => `- ${item.name}: ${item.cpu.toFixed(1)}% CPU, ${megabytes(item.memoryBytes)}`,
    ),
    "",
    `Errors: ${data.errors.length}`,
    ...data.errors.map(
      (item) => `- ${withoutPrivateData(item.message)} (${item.count}x, last ${item.lastAt})`,
    ),
  ].join("\n");
}
