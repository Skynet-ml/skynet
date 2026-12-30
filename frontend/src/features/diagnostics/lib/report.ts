import type { DiagnosticsData } from "../types";

/**
 * The report for support, always in English. Commands, log lines and error
 * texts stay out: they can hold paths, prompts and secrets that no filter can clean for sure.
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
    `Errors: ${data.errors ? data.errors.length : "not readable"}`,
    ...(data.errors ?? []).map(
      (item) => `- ${item.code ? `${item.code}: ` : ""}${item.count}x, last ${item.lastAt}`,
    ),
  ].join("\n");
}
