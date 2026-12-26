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
import { cn } from "@/shared/lib/utils";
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
import { Plug } from "@/shared/ui/icons";
import { PanelHeading } from "@/shared/ui/panel-heading";
import { Button } from "@/shared/ui/primitives/button";
import { SearchInput } from "@/shared/ui/search-input";
import { Spinner } from "@/shared/ui/spinner";
import type { ProviderMeta } from "./providers";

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

/** One button of the directory: a preset that signs in, or a provider that takes a key. */
interface Entry {
  id: string;
  title: string;
  label: string;
  category: string | undefined;
  Mark: BrandMark | undefined;
  onClick: () => void;
}

/** The built-in servers that are not connected yet, by category, with a search. */
export function ConnectorDirectory({
  presets,
  keyProviders,
  starting,
  spotlight,
  onConnect,
  onAddKey,
  children,
}: {
  presets: McpDirectoryEntry[];
  keyProviders: ProviderMeta[];
  /** The preset whose sign-in starts now; every button waits for it. */
  starting: string | null;
  spotlight: string | null;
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
      // Langfuse, the only provider that takes a pasted key, watches model calls.
      category: "monitoring",
      Mark: meta.Mark,
      onClick: () => onAddKey(meta),
    })),
    ...presets.map((preset) => ({
      id: preset.name,
      title: preset.title,
      label: formatMsg("connectors.mcp.connect", { name: preset.title }),
      category: preset.category,
      Mark: PRESET_MARKS[preset.name],
      onClick: () => onConnect(preset),
    })),
  ];
  const known = new Set<string | undefined>(CATEGORIES);
  const needle = query.trim().toLowerCase();
  const groups = [
    // An entry of a category that this app does not know still shows, with no heading.
    { id: "", title: "", entries: entries.filter((entry) => !known.has(entry.category)) },
    ...CATEGORIES.map((id) => ({
      id,
      title: msg(`connectors.mcp.category.${id}`),
      entries: entries.filter((entry) => entry.category === id),
    })),
  ]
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
    <div className="flex flex-col gap-2.5">
      <PanelHeading className="mb-0">{msg("connectors.mcp.directory")}</PanelHeading>
      <SearchInput
        size="sm"
        type="search"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        onClear={() => setQuery("")}
        placeholder={msg("connectors.mcp.search")}
        aria-label={msg("connectors.mcp.search")}
      />
      {/* Above the groups: the button that opens it can be far down the list. */}
      {children}
      {groups.length === 0 && (
        <p role="status" className="py-4 text-center text-sm text-muted-foreground">
          {msg("connectors.mcp.no_match")}
        </p>
      )}
      {groups.map((group) => (
        <div key={group.id} className="flex flex-col gap-1.5">
          {group.title && (
            <h4 className="text-xs font-medium text-muted-foreground">{group.title}</h4>
          )}
          <ul className="grid grid-cols-1 gap-1.5 sm:grid-cols-2">
            {group.entries.map(({ id, title, label, Mark, onClick }) => (
              <li key={id}>
                <Button
                  variant="outline"
                  size="sm"
                  data-mcp-connect={id}
                  onClick={onClick}
                  disabled={starting !== null}
                  className={cn(
                    "w-full justify-start",
                    spotlight === id && "ring-2 ring-primary motion-safe:animate-pulse",
                  )}
                  aria-label={label}
                >
                  <span className="flex size-4 items-center justify-center" aria-hidden="true">
                    {starting === id ? (
                      <Spinner />
                    ) : Mark ? (
                      <Mark size={14} />
                    ) : (
                      <Plug className="size-4" />
                    )}
                  </span>
                  <span className="truncate">{title}</span>
                </Button>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  );
}
