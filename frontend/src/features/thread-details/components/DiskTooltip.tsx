import type { ComputerLoad } from "@/features/local-engine/types";
import { formatBytes } from "@/shared/lib/formatters";
import { formatMsg, msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { TooltipBody } from "@/shared/ui/tooltip-button";

interface Space {
  readonly free: number;
  readonly total: number;
}

/** What the row of the disk shows: the disk that holds the chats, or all disks together when that one is not known. */
export function diskSpace({ diskFreeBytes, diskTotalBytes, disks }: ComputerLoad): Space | null {
  if (diskFreeBytes !== null && diskTotalBytes) return { free: diskFreeBytes, total: diskTotalBytes };
  return disks.length > 0 ? allSpace(disks) : null;
}

const allSpace = (disks: ComputerLoad["disks"]): Space => ({
  free: disks.reduce((sum, disk) => sum + disk.freeBytes, 0),
  total: disks.reduce((sum, disk) => sum + disk.totalBytes, 0),
});

const percentUsed = ({ free, total }: Space) =>
  new Intl.NumberFormat(getActiveIntlLocale(), { style: "percent" }).format((total - free) / total);
const usedOfTotal = ({ free, total }: Space) => `${formatBytes(total - free)} / ${formatBytes(total)}`;

/** The warning, the space over all disks, and each disk when there is more than the row already shows. */
export function DiskTooltip({ computer, shown }: { computer: ComputerLoad; shown: Space }) {
  const { disks, diskFreeBytes, diskLow, shortOf } = computer;
  const short = shortOf.includes("disk");
  const warning = msg(short ? "localUsage.host.disk" : "chat_details.disk.low");
  const [first] = disks;
  const single =
    disks.length === 1 && first?.freeBytes === shown.free && first.totalBytes === shown.total ? first : null;
  const all = disks.length > 1 ? allSpace(disks) : shown;
  const percent = percentUsed(all);
  return (
    <div className="flex flex-col gap-1.5 text-start tabular-nums">
      {(short || diskLow) && (
        <TooltipBody
          title={
            diskFreeBytes === null
              ? warning
              : `${warning} · ${formatMsg("chat_details.disk.free", { free: formatBytes(diskFreeBytes) })}`
          }
          detail={short && msg("chat_details.disk.advice")}
        />
      )}
      <TooltipBody
        title={
          disks.length > 1
            ? formatMsg("chat_details.disk.free_across", { free: formatBytes(all.free), count: disks.length })
            : formatMsg("chat_details.disk.free_of", { free: formatBytes(all.free), total: formatBytes(all.total) })
        }
        detail={
          disks.length > 1
            ? formatMsg("chat_details.disk.used_of", {
                used: formatBytes(all.total - all.free),
                total: formatBytes(all.total),
                percent,
              })
            : single
              ? formatMsg("chat_details.disk.used_one", { percent, name: single.label ?? single.mount })
              : formatMsg("chat_details.disk.used", { percent })
        }
      />
      {disks.length > 0 && !single && (
        <ul className="grid grid-cols-[minmax(0,1fr)_auto_auto] gap-x-3 gap-y-0.5 font-normal">
          {disks.map((disk) => {
            const space = { free: disk.freeBytes, total: disk.totalBytes };
            return (
              <li key={disk.mount} className="col-span-3 grid grid-cols-subgrid">
                <span className="flex min-w-0 gap-1.5">
                  <span dir={disk.label === null ? "ltr" : "auto"} className="truncate">
                    {disk.label ?? disk.mount}
                  </span>
                  {disk.storage && <span className="shrink-0 text-muted-foreground">{msg("chat_details.disk.storage")}</span>}
                </span>
                <span dir="ltr">{usedOfTotal(space)}</span>
                <span className="text-end">{percentUsed(space)}</span>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
