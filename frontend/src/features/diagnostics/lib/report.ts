import type { DiagnosticsData } from "../types";

/**
 * The report for support, always in English. Commands, log lines and error
 * texts stay out: they can hold paths, prompts and secrets that no filter can clean for sure.
 */
export function reportText(data: DiagnosticsData): string {
  const megabytes = (bytes: number) => `${Math.round(bytes / 1024 ** 2)} MB`;
  const { service, computer, slowSteps } = data;
  return [
    `Skynet ${service.version}`,
    `System: ${service.system}`,
    `Checked: ${data.checkedAt}`,
    ...(service.startedAt ? [`Service started: ${service.startedAt}`] : []),
    ...(data.monitor ? [`Monitor: ${data.monitor.state}, ${data.monitor.restarts} restarts`] : []),
    "",
    `Processes: ${data.processes.length}`,
    ...data.processes.map(
      (item) => `- ${item.name}: ${item.cpu.toFixed(1)}% CPU, ${megabytes(item.memoryBytes)}`,
    ),
    ...(computer
      ? [
          "",
          `Computer: ${computer.cpu === null ? "" : `${Math.round(computer.cpu)}% CPU, `}${computer.cores} cores, ${megabytes(computer.memoryFreeBytes)} of ${megabytes(computer.memoryTotalBytes)} memory free`,
          ...computer.disks.map(
            (disk) =>
              `Disk${disk.storage ? " with the chats" : ""}: ${megabytes(disk.freeBytes)} of ${megabytes(disk.totalBytes)} free`,
          ),
          ...(computer.heat ? [`Heat: ${computer.heat}`] : []),
          ...(computer.shortOf.length ? [`Short of: ${computer.shortOf.join(", ")}`] : []),
          ...(computer.power
            ? [`Power: ${computer.power.onBattery ? "battery" : "mains"}${computer.power.lowPowerMode ? ", low power mode" : ""}`]
            : []),
        ]
      : []),
    "",
    `Slow steps: ${slowSteps ? slowSteps.count : "not readable"}`,
    ...(slowSteps?.slowest ?? []).map(
      (step) => `- ${step.name ?? "other"}: ${Math.round(step.milliseconds)} ms, ${step.at}`,
    ),
    "",
    `Errors: ${data.errors ? data.errors.length : "not readable"}`,
    ...(data.errors ?? []).map(
      (item) => `- ${item.code ? `${item.code}: ` : ""}${item.count}x, last ${item.lastAt}`,
    ),
  ].join("\n");
}
