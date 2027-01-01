import { formatBytes } from "@/shared/lib/formatters";
import { msg } from "@/shared/lib/messages";
import { Cpu, Gauge, HardDrive, Lightning, Thermometer, Warning } from "@/shared/ui/icons";
import { InfoRows, type InfoRow } from "@/shared/ui/info-rows";
import type { ComputerLoad } from "../types";

function powerText({ onBattery, charge, lowPowerMode }: NonNullable<ComputerLoad["power"]>) {
  const source = onBattery ? msg("diagnostics.on_battery") : msg("diagnostics.on_mains");
  return [
    charge === null ? source : `${source} · ${charge}%`,
    ...(lowPowerMode ? [msg("diagnostics.low_power")] : []),
  ].join(" · ");
}

/** How busy the whole computer is. A value that the computer does not give has no row. */
export function ComputerRows({ computer }: { computer: ComputerLoad }) {
  const free = (part: number, total: number) =>
    msg("diagnostics.free_of", { free: formatBytes(part), total: formatBytes(total) });
  const rows: InfoRow[] = [
    {
      icon: Cpu,
      label: msg("diagnostics.cpu"),
      value: msg(computer.cpu === null ? "diagnostics.cores" : "diagnostics.cores_busy", {
        count: computer.cores,
        percent: Math.round(computer.cpu ?? 0),
      }),
    },
    {
      icon: Gauge,
      label: msg("diagnostics.memory"),
      value: free(computer.memoryFreeBytes, computer.memoryTotalBytes),
    },
  ];
  for (const disk of computer.disks)
    rows.push({
      icon: HardDrive,
      label: msg(disk.storage ? "diagnostics.disk_of_chats" : "diagnostics.disk_named", {
        name: `\u2068${disk.label ?? disk.mount}\u2069`,
      }),
      value: free(disk.freeBytes, disk.totalBytes),
    });
  if (!computer.disks.length && computer.diskFreeBytes !== null && computer.diskTotalBytes !== null)
    rows.push({
      icon: HardDrive,
      label: msg("diagnostics.disk"),
      value: free(computer.diskFreeBytes, computer.diskTotalBytes),
    });
  if (computer.power)
    rows.push({ icon: Lightning, label: msg("diagnostics.power"), value: powerText(computer.power) });
  if (computer.heat)
    rows.push({
      icon: Thermometer,
      label: msg("diagnostics.heat"),
      value: msg(`diagnostics.heat_${computer.heat}`),
    });
  if (computer.shortOf.length > 0)
    rows.push({
      icon: Warning,
      label: msg("diagnostics.short_of"),
      value: computer.shortOf.map((kind) => msg(`diagnostics.short_${kind}`)).join(" · "),
    });
  return <InfoRows className="max-w-md text-sm" rows={rows} />;
}
