"use client";

import type { Wait } from "@/shared/hooks/use-wait";
import type { PluginDirectoryEntry } from "@/shared/lib/api";
import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";
import { BrowseCard, BrowseGroups } from "@/shared/ui/browse";
import { Plus } from "@/shared/ui/icons";
import { CliLogos } from "@/shared/ui/provider-logo";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Bone, IconButtonBone } from "@/shared/ui/skeleton";
import { Spinner } from "@/shared/ui/spinner";
import { WaitProgress } from "@/shared/ui/wait-progress";

import { IconAction } from "./InstalledSkills";
import { PluginLogo } from "./PluginLogo";

// Each marketplace names its categories freely; these are the ones in use, under one name each.
const GROUPS: Array<{ title: MessageKey; names: string[] }> = [
  {
    title: "settings.plugins.category.productivity",
    names: ["productivity", "automation", "business & operations"],
  },
  {
    title: "connectors.mcp.category.code",
    names: ["development", "developer tools", "engineering", "testing", "migration"],
  },
  { title: "connectors.mcp.category.data", names: ["database", "data & analytics"] },
  { title: "connectors.mcp.category.design", names: ["design", "creativity"] },
  { title: "connectors.mcp.category.communication", names: ["communication"] },
  { title: "connectors.mcp.category.monitoring", names: ["monitoring"] },
  { title: "connectors.mcp.category.cloud", names: ["deployment"] },
  { title: "settings.plugins.category.security", names: ["security"] },
  {
    title: "settings.plugins.category.learning",
    names: ["learning", "education & research", "scientific research", "math"],
  },
];
const OTHER: MessageKey = "settings.plugins.category.other";
const GROUP_OF = new Map(GROUPS.flatMap(({ title, names }) => names.map((name) => [name, title])));

// The directory holds hundreds of plugins: each group starts with these, and a click shows the rest.
const FIRST = 8;

/** Group the entries that match the search. A group whose name matches keeps all its entries. */
export function directoryGroups(entries: PluginDirectoryEntry[], needle: string) {
  const groups = new Map<MessageKey, PluginDirectoryEntry[]>(
    [...GROUPS.map(({ title }) => title), OTHER].map((title) => [title, []]),
  );
  for (const entry of entries)
    groups.get(GROUP_OF.get(entry.category?.trim().toLowerCase() ?? "") ?? OTHER)?.push(entry);
  return [...groups]
    .map(([title, all]) => ({
      title,
      entries:
        !needle || msg(title).toLowerCase().includes(needle)
          ? all
          : all.filter((entry) =>
              [entry.name, entry.description, entry.author, ...entry.offers.map(({ cli }) => cli)]
                .join("\n")
                .toLowerCase()
                .includes(needle),
            ),
    }))
    .filter((group) => group.entries.length > 0);
}

/** The bones of the first group of `PluginDirectory`. */
export function PluginDirectorySkeleton() {
  return (
    <SkeletonStatus>
      <div className="flex flex-col gap-1.5">
        <Bone className="h-4 w-24" />
        <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2">
          {Array.from({ length: FIRST }, (_, index) => (
            <div
              key={index}
              className="flex items-center gap-2.5 rounded-lg border border-border/50 py-2 ps-3 pe-1.5"
            >
              <Bone className="size-7" />
              <div className="flex min-w-0 flex-1 flex-col gap-1.5">
                <Bone className="h-3.5 w-2/5" />
                <Bone className="h-3 w-4/5" />
              </div>
              <IconButtonBone />
            </div>
          ))}
        </div>
      </div>
    </SkeletonStatus>
  );
}

/** The plugins that this Mac can install, in groups, each with an install button. */
export function PluginDirectory({
  groups,
  installing,
  waitOf,
  onOpen,
  onInstall,
}: {
  groups: ReturnType<typeof directoryGroups>;
  installing: ReadonlySet<string>;
  /** How long the install of an entry takes so far. */
  waitOf: (id: string) => Wait | null;
  onOpen: (entry: PluginDirectoryEntry, opener: HTMLElement) => void;
  onInstall: (entry: PluginDirectoryEntry) => void;
}) {
  return (
    <BrowseGroups
      groups={groups.map(({ title, entries }) => ({ id: title, title: msg(title), entries }))}
      limit={FIRST}
    >
      {(entry) => {
        const busy = installing.has(entry.id);
        return (
          <BrowseCard
            key={entry.id}
            className="flex-wrap"
            onClick={(event) => onOpen(entry, event.currentTarget)}
            logo={<PluginLogo plugin={entry} directory />}
            title={entry.name}
            badges={<CliLogos of={entry.offers} />}
            description={entry.description}
            action={
              <>
                <IconAction
                  label={formatMsg("settings.plugins.install_aria", { name: entry.name })}
                  className="shrink-0"
                  disabled={busy}
                  aria-busy={busy || undefined}
                  onClick={() => onInstall(entry)}
                >
                  {busy ? <Spinner name="plugin-install" size="sm" idle={<Plus className="size-4" />} /> : <Plus className="size-4" />}
                </IconAction>
                <WaitProgress
                  wait={waitOf(entry.id)}
                  label={formatMsg("settings.plugins.installing", { name: entry.name })}
                  className="max-w-none basis-full ps-3 pe-1.5 pb-2"
                />
              </>
            }
          />
        );
      }}
    </BrowseGroups>
  );
}
