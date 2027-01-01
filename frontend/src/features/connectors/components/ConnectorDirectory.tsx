"use client";

import * as React from "react";
import Aws from "@lobehub/icons/es/Aws";
import Cloudflare from "@lobehub/icons/es/Cloudflare";
import Exa from "@lobehub/icons/es/Exa";
import Github from "@lobehub/icons/es/Github";
import HuggingFace from "@lobehub/icons/es/HuggingFace";
import Jina from "@lobehub/icons/es/Jina";
import LangSmith from "@lobehub/icons/es/LangSmith";
import Microsoft from "@lobehub/icons/es/Microsoft";
import Notion from "@lobehub/icons/es/Notion";
import Railway from "@lobehub/icons/es/Railway";
import Tavily from "@lobehub/icons/es/Tavily";
import Vercel from "@lobehub/icons/es/Vercel";
import type { McpDirectoryEntry } from "@/shared/lib/api";
import { formatMsg, msg } from "@/shared/lib/messages";
import {
  BigQuery,
  Firecrawl,
  GitLab,
  GoogleDrive,
  Kaggle,
  Linear,
  Sentry,
  Stripe,
  Supabase,
} from "@/shared/ui/brand-marks";
import { BrowseCard, BrowseGroups, BrowseSection } from "@/shared/ui/browse";
import { Plus } from "@/shared/ui/icons";
import { Spinner } from "@/shared/ui/spinner";
import type { ProviderMeta } from "./providers";
import { RowAction } from "./RowAction";
import { ServerLogo } from "./ServerLogo";

type BrandMark = React.ComponentType<{ size: number }>;

/** The brand mark of each remote server preset, by preset name. */
export const PRESET_MARKS: Record<string, BrandMark> = {
  linear: Linear.Mark,
  notion: Notion,
  sentry: Sentry.Mark,
  stripe: Stripe.Mark,
  vercel: Vercel,
  huggingface: HuggingFace.Color,
  exa: Exa.Color,
  tavily: Tavily.Color,
  kaggle: Kaggle.Mark,
  gitlab: GitLab.Mark,
  supabase: Supabase.Mark,
  langsmith: LangSmith.Color,
  github: Github,
  bigquery: BigQuery.Mark,
  google_drive: GoogleDrive.Mark,
  firecrawl: Firecrawl.Mark,
  cloudflare: Cloudflare.Color,
  cloudflare_docs: Cloudflare.Color,
  railway: Railway,
  jina: Jina,
  microsoft_learn: Microsoft.Color,
  aws_knowledge: Aws.Color,
};

/** The marks that have no colour version; the moving band shows only logos in colour. */
export const MONO_MARKS: ReadonlySet<BrandMark> = new Set([Notion, Vercel, Github, Railway, Jina]);

/** The host of a preset's server, which also names its logo. */
export const presetHost = (preset: McpDirectoryEntry) =>
  URL.canParse(preset.url) ? new URL(preset.url).hostname : undefined;

/** The groups of the directory, in the order that the page shows them. */
const CATEGORIES = [
  "issues",
  "docs",
  "code",
  "data",
  "analytics",
  "cloud",
  "monitoring",
  "payments",
  "search",
  "ml",
  "design",
  "customers",
  "communication",
] as const;

/** The name of a category, or undefined for one that this app does not know. */
export function categoryName(category: string | undefined): string | undefined {
  const known = CATEGORIES.find((id) => id === category);
  return known && msg(`connectors.mcp.category.${known}`);
}

/** Put entries in the directory's groups, in page order, without the empty groups. */
export function groupByCategory<E extends { category?: string }>(entries: E[]) {
  const known = new Set<string | undefined>(CATEGORIES);
  return [
    // An entry of a category that this app does not know still shows, with no heading.
    { id: "", title: "", entries: entries.filter((entry) => !known.has(entry.category)) },
    ...CATEGORIES.map((id) => ({
      id,
      title: msg(`connectors.mcp.category.${id}`),
      entries: entries.filter((entry) => entry.category === id),
    })),
  ].filter((group) => group.entries.length > 0);
}

// Langfuse, the only provider that takes a pasted key, watches model calls.
export const KEY_PROVIDER_CATEGORY = "monitoring";

/** One card of the directory: a preset that signs in, or a provider that takes a key. */
interface Entry {
  id: string;
  title: string;
  label: string;
  category: string | undefined;
  Mark: BrandMark | undefined;
  /** Where the logo comes from when there is no mark. */
  host?: string;
  onConnect: () => void;
}

/** The built-in servers that are not connected yet, by category, with a search. */
export function ConnectorDirectory({
  presets,
  keyProviders,
  starting,
  spotlight,
  onOpen,
  onConnect,
  onAddKey,
  children,
}: {
  presets: McpDirectoryEntry[];
  keyProviders: ProviderMeta[];
  /** The preset whose sign-in starts now; every button waits for it. */
  starting: string | null;
  spotlight: string | null;
  /** Open the page of a connector. */
  onOpen: (id: string, from: HTMLElement) => void;
  onConnect: (preset: McpDirectoryEntry) => void;
  onAddKey: (meta: ProviderMeta) => void;
  /** The credentials form of a key provider, when it is open here. */
  children?: React.ReactNode;
}) {
  const [query, setQuery] = React.useState("");
  const entries: Entry[] = [
    ...keyProviders.map((meta) => ({
      id: meta.id,
      title: meta.name,
      label: formatMsg("connectors.mcp.add_key", { name: meta.name }),
      category: KEY_PROVIDER_CATEGORY,
      Mark: meta.Mark,
      onConnect: () => onAddKey(meta),
    })),
    ...presets.map((preset) => ({
      id: preset.name,
      title: preset.title,
      label: formatMsg("connectors.mcp.connect", { name: preset.title }),
      category: preset.category,
      Mark: PRESET_MARKS[preset.name],
      host: presetHost(preset),
      onConnect: () => onConnect(preset),
    })),
  ];
  const needle = query.trim().toLowerCase();
  const groups = groupByCategory(entries)
    .map((group) =>
      group.title.toLowerCase().includes(needle) && group.title
        ? group
        : {
            ...group,
            entries: group.entries.filter((entry) => entry.title.toLowerCase().includes(needle)),
          },
    )
    .filter((group) => group.entries.length > 0);

  return (
    <BrowseSection
      title={msg("connectors.mcp.directory")}
      query={query}
      onQuery={setQuery}
      searchLabel={msg("connectors.mcp.search")}
      noMatch={groups.length === 0 && msg("connectors.mcp.no_match")}
    >
      {/* Above the groups: the card that opens it can be far down the list. */}
      {children}
      <BrowseGroups groups={groups}>
        {({ id, title, label, Mark, host, onConnect: connect }) => (
          <BrowseCard
            key={id}
            onClick={(event) => onOpen(id, event.currentTarget)}
            className={
              spotlight === id ? "ring-2 ring-primary motion-safe:animate-pulse" : undefined
            }
            logo={
              <span className="flex size-7 shrink-0 items-center justify-center" aria-hidden="true">
                {Mark ? <Mark size={22} /> : <ServerLogo host={host} className="size-6" />}
              </span>
            }
            title={title}
            description={host}
            action={
              <RowAction
                label={label}
                data-mcp-connect={id}
                className="shrink-0"
                disabled={starting !== null}
                aria-busy={starting === id || undefined}
                onClick={connect}
              >
                {starting === id ? <Spinner size="sm" name="connector-connect" idle={<Plus className="size-4" />} /> : <Plus className="size-4" />}
              </RowAction>
            }
          />
        )}
      </BrowseGroups>
    </BrowseSection>
  );
}
