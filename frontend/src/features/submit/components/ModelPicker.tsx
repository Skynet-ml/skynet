"use client";

import { MicroPill } from "@/shared/ui/model-chip";
import * as React from "react";
import { motion, useReducedMotion } from "motion/react";
import { Check, CaretDown, Info, Warning } from "@/shared/ui/icons";
import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";

import { cn } from "@/shared/lib/utils";
import { FOCUS_RING_INSET, FOCUS_RING_OFFSET } from "@/shared/lib/focus-ring";
import { moveByArrowKeys } from "@/shared/lib/radio-navigation";
import { selectTriggerClass } from "@/shared/ui/primitives/select";
import { TOUCH_FIELD } from "@/shared/ui/touch";
import {
  getModelCatalog,
  cachedCatalog,
  rankMeasure,
  rankModels,
  type ModelRanking,
} from "@/shared/lib/model-catalog";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/primitives/popover";
import { ProviderLogo } from "@/shared/ui/provider-logo";
import { HIGHLIGHT_TRANSITION } from "@/shared/ui/motion";
import {
  formatNumber as number,
  ModelDetailsTip,
  RowIconTip,
} from "@/shared/ui/model-details-tip";
import { modelProviderSlug } from "@/shared/lib/model-provider";
import { litellmProviderForByok } from "@/features/billing";
import { getModelPrivacy } from "@/shared/lib/api";
import type {
  CatalogModel,
  CatalogProvider,
  ModelCatalogResponse,
  ModelDataPolicy,
} from "@/shared/types/api";
import { SearchInput } from "@/shared/ui/search-input";
import { useWait } from "@/shared/hooks/use-wait";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Bone } from "@/shared/ui/skeleton";
import { WaitProgress } from "@/shared/ui/wait-progress";

/** A picker group: models paid with Skynet credits, or models the user's own keys serve. */
export type ModelPickerGroup = "credits" | "byok";

const GROUP_LABEL_KEYS: Record<ModelPickerGroup, MessageKey> = {
  credits: "agent.model_menu.group_credits",
  byok: "submit.modelpicker.group_byok",
};

interface ModelPickerProps {
  value: string;
  onChange: (next: string) => void;
  onSelect?: (model: CatalogModel, group: ModelPickerGroup) => void;
  selectedByokProvider?: string | null;
  /** The group of the saved model, so a model both groups list shows one check. */
  selectedSource?: "managed" | "byok";
  id?: string;
  placeholder?: string;
  disabled?: boolean;
  className?: string;
  /** Constrain picks to this provider slug (e.g. "openai"). */
  providerFilter?: string;
  /**
   * The Skynet credits group. Undefined loads the managed catalog; an empty
   * list hides the group (the local backend cannot run managed models).
   */
  creditModels?: CatalogModel[];
  /**
   * The My keys group: the account's BYOK catalog, narrowed to `byokProviders`,
   * the LiteLLM provider slugs the user saved a key for. Undefined providers
   * keep the whole list, for a catalog the server already scopes.
   */
  byokCatalog?: ModelCatalogResponse | null;
  byokProviders?: string[];
  /** The state of the lists that the parent reads. */
  listStatus?: "loading" | "ready" | "failed";
  /** A first row that picks no model; the trigger shows it when the value is empty. */
  noneLabel?: string;
}

const RANKINGS: ModelRanking[] = ["best_value", "smartest", "fastest"];

const RANKING_LABEL_KEYS: Record<ModelRanking, MessageKey> = {
  best_value: "submit.modelpicker.tab.best_value",
  smartest: "submit.modelpicker.tab.smartest",
  fastest: "submit.modelpicker.tab.fastest",
};

const COLUMN_LABEL_KEYS: Record<ModelRanking, MessageKey> = {
  best_value: "submit.modelpicker.col.best_value",
  smartest: "submit.modelpicker.col.smartest",
  fastest: "submit.modelpicker.col.fastest",
};

// Each score's help is a title of at most five words and a muted description
// of at most two sentences; model-picker-help.test.ts holds every catalog to it.
const COLUMN_HELP_KEYS: Record<ModelRanking, [MessageKey, MessageKey]> = {
  best_value: [
    "submit.modelpicker.col.best_value_help",
    "submit.modelpicker.col.best_value_help_note",
  ],
  smartest: ["submit.modelpicker.col.smartest_help", "submit.modelpicker.col.smartest_help_note"],
  fastest: ["submit.modelpicker.col.fastest_help", "submit.modelpicker.col.fastest_help_note"],
};

// The score and link columns have fixed widths, so the header lines up with
// every row and a row without an Artificial Analysis link keeps its score in place.
const SCORE_COL = "w-20 shrink-0 text-end";
const LINKS_COL = "flex w-14 shrink-0 justify-end lg:w-12";

/**
 * The number the active tab ranks by: points per blended dollar, intelligence
 * index, or output tokens per second. The column header names the unit.
 */
function RankScore({ model, ranking }: { model: CatalogModel; ranking: ModelRanking }) {
  const value = rankMeasure(model, ranking);
  const text =
    value == null
      ? ""
      : value === Number.POSITIVE_INFINITY
        ? "∞"
        : // Points per token is tiny; per $1M of tokens reads as a plain number.
          number(ranking === "best_value" ? value / 1e6 : value, ranking === "fastest" ? 0 : 1);
  return (
    <span className={cn(SCORE_COL, "text-[0.6875rem] tabular-nums text-muted-foreground")}>
      {text}
    </span>
  );
}

/** The sticky column header: rank, model, the active tab's score with its meaning in a tooltip, and links. */
function ColumnHeader({ ranking }: { ranking: ModelRanking }) {
  return (
    <div className="sticky top-0 z-10 flex items-center bg-background text-[0.625rem] font-semibold text-muted-foreground">
      <div className="flex min-w-0 flex-1 items-center gap-2 px-3 py-1">
        <span className="w-5 shrink-0 text-center">{msg("submit.modelpicker.col.rank")}</span>
        <span className="min-w-0 flex-1 truncate text-start">
          {msg("submit.modelpicker.col.model")}
        </span>
        <span className={cn(SCORE_COL, "flex justify-end lg:-my-0.5 lg:[&_button]:min-h-[24px]")}>
          <RowIconTip
            label={msg("submit.modelpicker.col.help_label")}
            icon={
              <>
                <span className="truncate">{msg(COLUMN_LABEL_KEYS[ranking])}</span>
                <Info className="size-3 shrink-0" aria-hidden="true" />
              </>
            }
            className="w-auto max-w-full gap-1 px-0 text-muted-foreground lg:size-auto"
            contentClassName="max-w-60 px-2.5 py-2 text-start leading-snug text-pretty"
          >
            <span className="block text-center">{msg(COLUMN_HELP_KEYS[ranking][0])}</span>
            <span className="mt-0.5 block text-[0.6875rem] font-normal text-muted-foreground">
              {msg(COLUMN_HELP_KEYS[ranking][1])}
            </span>
          </RowIconTip>
        </span>
        <span className="size-3.5 shrink-0" aria-hidden="true" />
      </div>
      <span className={cn(LINKS_COL, "justify-center truncate")}>
        {msg("submit.modelpicker.col.links")}
      </span>
    </div>
  );
}

// Gold, silver and bronze. Banded face stops fake the streaks of polished
// metal; a rim lit from the top-left and a bevel lit from the bottom-right
// give the coin its struck edge. The metal already says 1st, 2nd and 3rd, so
// it carries no number.
const MEDALS = [
  { light: "#fff8d6", mid: "#f0c03a", dark: "#b07a14", deep: "#6e4605", ribbon: "#a3261f" },
  { light: "#ffffff", mid: "#cfd6df", dark: "#8792a2", deep: "#4b5563", ribbon: "#24508f" },
  { light: "#ffe4cc", mid: "#d48848", dark: "#8f4c1d", deep: "#55280b", ribbon: "#2f6b3a" },
];

function RankBadge({ rank }: { rank: number }) {
  const id = React.useId();
  const medal = MEDALS[rank - 1];
  if (!medal) {
    return (
      <span className="flex w-5 shrink-0 justify-center text-[0.625rem] font-semibold tabular-nums text-muted-foreground">
        {rank}
      </span>
    );
  }
  const face = `${id}face`;
  const rim = `${id}rim`;
  const bevel = `${id}bevel`;
  const shine = `${id}shine`;
  return (
    <svg
      viewBox="0 0 20 24"
      className="-my-0.5 h-6 w-5 shrink-0 drop-shadow-sm"
      role="img"
      aria-label={String(rank)}
    >
      <defs>
        <linearGradient id={face} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor={medal.light} />
          <stop offset="0.22" stopColor={medal.mid} />
          <stop offset="0.42" stopColor={medal.light} />
          <stop offset="0.58" stopColor={medal.mid} />
          <stop offset="0.8" stopColor={medal.dark} />
          <stop offset="1" stopColor={medal.mid} />
        </linearGradient>
        <linearGradient id={rim} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor={medal.light} />
          <stop offset="0.45" stopColor={medal.dark} />
          <stop offset="1" stopColor={medal.deep} />
        </linearGradient>
        <linearGradient id={bevel} x1="1" y1="1" x2="0" y2="0">
          <stop offset="0" stopColor={medal.light} />
          <stop offset="0.5" stopColor={medal.mid} />
          <stop offset="1" stopColor={medal.deep} />
        </linearGradient>
        <radialGradient id={shine} cx="0.5" cy="0.5" r="0.5">
          <stop offset="0" stopColor="#fff" stopOpacity="0.85" />
          <stop offset="1" stopColor="#fff" stopOpacity="0" />
        </radialGradient>
      </defs>
      <path d="M3 0h5l3.5 9.5h-5z" fill={medal.ribbon} />
      <path d="M5 0h1.2l3.5 9.5H8.5z" fill="#fff" opacity="0.35" />
      <path d="M17 0h-5L8.5 9.5h5z" fill={medal.ribbon} />
      <path d="M17 0h-5L8.5 9.5h5z" fill="#000" opacity="0.18" />
      <path d="M15 0h-1.2l-3.5 9.5h1.2z" fill="#fff" opacity="0.25" />
      <circle cx="10" cy="15.5" r="7.6" fill={`url(#${rim})`} />
      <circle cx="10" cy="15.5" r="6.5" fill={`url(#${bevel})`} />
      <circle cx="10" cy="15.5" r="5.7" fill={`url(#${face})`} />
      <ellipse
        cx="8"
        cy="13.2"
        rx="3"
        ry="1.6"
        transform="rotate(-35 8 13.2)"
        fill={`url(#${shine})`}
      />
    </svg>
  );
}

/** Searchable combobox with one group for Skynet credits and one for the user's own keys. */
export function ModelPicker({
  value,
  onChange,
  onSelect,
  selectedByokProvider,
  selectedSource,
  id,
  placeholder = msg("auto.features.submit.components.modelpicker.literal.1"),
  disabled,
  className,
  providerFilter,
  creditModels,
  byokCatalog,
  byokProviders,
  listStatus = "ready",
  noneLabel,
}: ModelPickerProps) {
  const [open, setOpen] = React.useState(false);
  const [query, setQuery] = React.useState("");
  const loadsCatalog = creditModels === undefined;
  // Use cached catalog instantly (prefetched on module load); fallback to async
  const [catalog, setCatalog] = React.useState<{
    providers: CatalogProvider[];
    models: CatalogModel[];
  } | null>(cachedCatalog);
  const [catalogFailed, setCatalogFailed] = React.useState(false);
  const inputRef = React.useRef<HTMLInputElement>(null);
  // The account's data policy only governs platform-paid calls; BYOK runs follow
  // the user's own OpenRouter settings, so it is read only for the managed list.
  const [dataPolicy, setDataPolicy] = React.useState<ModelDataPolicy | null>(null);

  // Re-read on every open so a change made in Settings shows without a reload.
  React.useEffect(() => {
    if (!open || !loadsCatalog) return;
    let cancelled = false;
    getModelPrivacy()
      .then((p) => {
        if (!cancelled) setDataPolicy(p.data_policy);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [open, loadsCatalog]);
  const showRetention = loadsCatalog && dataPolicy !== null;

  // If cache wasn't ready at mount time, await it; each open tries again after a failure.
  const failedRef = React.useRef(false);
  React.useEffect(() => {
    // A close must not send a request or clear the failure text.
    if (catalog || !loadsCatalog || (failedRef.current && !open)) return;
    let cancelled = false;
    failedRef.current = false;
    setCatalogFailed(false);
    getModelCatalog()
      .then((c) => {
        if (!cancelled) setCatalog(c);
      })
      .catch(() => {
        if (cancelled) return;
        failedRef.current = true;
        setCatalogFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, [open, catalog, loadsCatalog]);
  const catalogMissing = loadsCatalog && !catalog;
  const listsLoading = listStatus === "loading" || (catalogMissing && !catalogFailed);
  const listsFailed = listStatus === "failed" || (catalogMissing && catalogFailed);
  const listsWait = useWait({ key: "submit-models", active: listsLoading, failed: listsFailed });

  const byokProviderSet = React.useMemo(
    () => (byokProviders ? new Set(byokProviders) : null),
    [byokProviders],
  );

  const groups = React.useMemo(() => {
    const credits = creditModels ?? catalog?.models ?? [];
    // Only surface models the user's saved keys can route to. The server
    // already scopes the catalog per account; this guards a stale client
    // cache. Custom-endpoint entries carry the vault slug, so resolve it to
    // the LiteLLM prefix before matching.
    const byok = (byokCatalog?.models ?? []).filter(
      (m) =>
        !byokProviderSet ||
        byokProviderSet.has(litellmProviderForByok(m.byok_provider ?? m.provider)),
    );
    const scoped = (rows: CatalogModel[]) =>
      providerFilter ? rows.filter((m) => m.provider === providerFilter) : rows;
    return [
      { group: "credits" as const, models: scoped(credits) },
      { group: "byok" as const, models: scoped(byok) },
    ];
  }, [creditModels, catalog, byokCatalog, byokProviderSet, providerFilter]);

  const [ranking, setRanking] = React.useState<ModelRanking>("best_value");
  const prefersReduced = useReducedMotion();
  const sections = React.useMemo(() => {
    const q = query.trim().toLowerCase();
    return groups
      .map(({ group, models }) => ({
        group,
        rows: rankModels(
          q
            ? models.filter(
                (m) =>
                  m.value.toLowerCase().includes(q) ||
                  m.label.toLowerCase().includes(q) ||
                  !!m.display_name?.toLowerCase().includes(q),
              )
            : models,
          ranking,
        ),
      }))
      .filter((section) => section.rows.length > 0);
  }, [groups, query, ranking]);
  const showNone = !!noneLabel && !query.trim();

  // A provider can fan out across data centers, so each row names the
  // endpoint it resolves through. A My keys row reads its own catalog first,
  // which alone names a custom endpoint's connection.
  const providerLabel = React.useCallback(
    (m: CatalogModel, group: ModelPickerGroup): string => {
      const providers = group === "byok" ? (byokCatalog?.providers ?? []) : [];
      const base =
        [...providers, ...(catalog?.providers ?? [])].find((p) => p.slug === m.provider)?.label ??
        m.provider;
      if (!m.data_center) return base;
      return formatMsg("auto.features.submit.components.modelpicker.template.2", {
        p1: base,
        p2: m.data_center,
      });
    },
    [catalog, byokCatalog],
  );

  const isSelected = React.useCallback(
    (model: CatalogModel, group: ModelPickerGroup) =>
      model.value === value &&
      (!selectedSource || (selectedSource === "byok") === (group === "byok")) &&
      (group !== "byok" || !selectedByokProvider || model.byok_provider === selectedByokProvider),
    [selectedByokProvider, selectedSource, value],
  );
  const selectedModel = groups
    .map(({ group, models }) => models.find((m) => isSelected(m, group)))
    .find(Boolean);

  const close = () => {
    setOpen(false);
    setQuery("");
  };
  const commit = (model: CatalogModel, group: ModelPickerGroup) => {
    onChange(model.value);
    onSelect?.(model, group);
    close();
  };

  return (
    // The list is a portaled popover, not an absolutely-positioned child:
    // inside a scrollable dialog body an absolute dropdown still counts
    // toward the container's scrollable overflow, so opening it grew a
    // scrollbar on the whole panel. Radix also brings dismissal, Escape
    // layering under a parent dialog, and edge-collision flipping.
    // ``modal``: the parent dialog's scroll lock blocks wheel events on
    // everything outside its subtree — including this portaled content — so
    // the popover must own a scroll-lock layer that whitelists its list.
    <Popover open={open} onOpenChange={setOpen} modal>
      <PopoverTrigger asChild>
        <button
          type="button"
          id={id}
          disabled={disabled}
          // PopoverTrigger sets data-state=open, so the select's open style applies.
          className={cn(selectTriggerClass, TOUCH_FIELD, "w-full", className)}
          aria-haspopup="listbox"
        >
          {value ? (
            <span className="flex min-w-0 flex-1 items-center gap-2">
              <ProviderLogo slug={modelProviderSlug(value)} size={16} />
              <span className="truncate text-[0.8125rem]" dir="ltr">
                {selectedModel?.display_name || selectedModel?.label || value}
              </span>
            </span>
          ) : (
            <span
              className={cn(
                "flex min-w-0 flex-1 items-center gap-2",
                !noneLabel && "text-muted-foreground",
              )}
            >
              {noneLabel ?? placeholder}
            </span>
          )}
          <CaretDown
            className={cn(
              "size-4 shrink-0 text-muted-foreground transition-transform duration-150",
              open && "rotate-180",
            )}
          />
        </button>
      </PopoverTrigger>

      <PopoverContent
        align="start"
        sideOffset={4}
        role="listbox"
        className="flex w-(--radix-popover-trigger-width) flex-col overflow-hidden p-0"
        onOpenAutoFocus={(e) => {
          e.preventDefault();
          inputRef.current?.focus();
        }}
      >
        <div className="shrink-0 border-b border-border/50 p-2">
          <SearchInput
            size="sm"
            aria-label={msg("auto.features.submit.components.modelpicker.literal.4")}
            onClear={() => setQuery("")}
            ref={inputRef}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={msg("auto.features.submit.components.modelpicker.literal.4")}
          />
        </div>

        <div
          role="tablist"
          aria-label={msg("submit.modelpicker.tabs.aria")}
          onKeyDown={moveByArrowKeys}
          className="flex shrink-0 gap-1 border-b border-border/50 px-3 py-2"
        >
          {RANKINGS.map((r) => (
            <button
              key={r}
              type="button"
              role="tab"
              aria-selected={ranking === r}
              tabIndex={ranking === r ? 0 : -1}
              onClick={() => setRanking(r)}
              className={cn(
                "relative min-h-[44px] flex-1 cursor-pointer rounded-soft px-2 py-1 text-xs font-medium transition-colors duration-150 lg:min-h-0",
                FOCUS_RING_OFFSET,
                ranking === r
                  ? "text-primary-foreground"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              {ranking === r && (
                <motion.span
                  layoutId="model-picker-ranking-active"
                  className="absolute inset-0 rounded-soft bg-primary-fill"
                  transition={prefersReduced ? { duration: 0 } : HIGHLIGHT_TRANSITION}
                />
              )}
              <span className="relative">{msg(RANKING_LABEL_KEYS[r])}</span>
            </button>
          ))}
        </div>

        {/* Keyed so a new tab starts at the top: each list is sorted
            best-first, and a kept scroll offset hid the best models. */}
        <motion.div
          key={ranking}
          initial={prefersReduced ? false : { opacity: 0, y: 6 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.18, ease: "easeOut" }}
          className="max-h-60 min-h-0 flex-1 overflow-y-auto edge-fade-y [--edge-fade-start:0px] pb-1"
        >
          {showNone && (
            <button
              type="button"
              onClick={() => {
                onChange("");
                close();
              }}
              className={cn(
                "flex min-h-[44px] w-full items-center gap-2 px-3 py-1.5 text-start text-sm transition-colors hover:bg-accent/70 lg:min-h-0",
                FOCUS_RING_INSET,
                !value && "bg-accent/50",
              )}
              role="option"
              aria-selected={!value}
            >
              <span className="w-5 shrink-0" aria-hidden="true" />
              <span className="min-w-0 flex-1 truncate text-[0.8125rem]">{noneLabel}</span>
              <Check className={cn("size-3.5 shrink-0", !value ? "opacity-100" : "opacity-0")} />
            </button>
          )}
          {sections.length === 0 && listsLoading ? (
            <div className="relative">
              <SkeletonStatus label={msg("submit.model_picker.loading")}>
                {["w-32", "w-40", "w-28", "w-36", "w-24"].map((width) => (
                  <div
                    key={width}
                    className="flex min-h-[44px] items-center gap-2 px-3 py-1.5 lg:min-h-0"
                  >
                    <span className="w-5 shrink-0" />
                    <Bone className="size-3.5" />
                    <Bone className={cn("my-0.5 h-3.5", width)} />
                    <Bone className="ms-auto h-3 w-8" />
                  </div>
                ))}
              </SkeletonStatus>
              <WaitProgress floating wait={listsWait} label={msg("submit.model_picker.loading")} />
            </div>
          ) : sections.length === 0 ? (
            <div className="px-3 py-8 text-center text-xs text-muted-foreground">
              {msg(
                listsFailed && groups.every(({ models }) => models.length === 0)
                  ? "submit.model_picker.load_failed"
                  : "auto.features.submit.components.modelpicker.3",
              )}
            </div>
          ) : (
            <ColumnHeader ranking={ranking} />
          )}
          {sections.map(({ group, rows }) => (
            <div key={group} role="group" aria-label={msg(GROUP_LABEL_KEYS[group])}>
              <div className="px-3 pb-1.5 pt-3 text-sm font-semibold text-foreground">
                {msg(GROUP_LABEL_KEYS[group])}
              </div>
              {rows.map((m, i) => (
                <div
                  key={`${m.provider}:${m.byok_provider ?? ""}:${m.data_center ?? ""}:${m.value}`}
                  className={cn(
                    "flex items-center transition-colors hover:bg-accent/70",
                    isSelected(m, group) && "bg-accent/50",
                  )}
                >
                  <button
                    type="button"
                    onClick={() => commit(m, group)}
                    title={providerLabel(m, group)}
                    className={cn(
                      "flex min-h-[44px] min-w-0 flex-1 items-center gap-2 px-3 py-1.5 text-start text-sm lg:min-h-0",
                      FOCUS_RING_INSET,
                      !m.available && "opacity-60",
                    )}
                    role="option"
                    aria-selected={isSelected(m, group)}
                  >
                    {rankMeasure(m, ranking) === null ? (
                      <span className="w-5 shrink-0" aria-hidden="true" />
                    ) : (
                      <RankBadge rank={i + 1} />
                    )}
                    <ProviderLogo slug={modelProviderSlug(m.value)} size={14} />
                    <span className="flex min-w-0 flex-1 flex-col" dir="ltr">
                      <span className="flex min-w-0 items-center gap-1.5">
                        <span className="truncate text-[0.8125rem]">
                          {m.display_name || m.label}
                        </span>
                        {showRetention &&
                          group === "credits" &&
                          dataPolicy === "zdr" &&
                          m.zero_retention === false && (
                            <MicroPill
                              className="bg-[var(--warning-dim)] text-[var(--warning)]"
                              title={msg("submit.modelpicker.zdr_unavailable")}
                              aria-label={msg("submit.modelpicker.zdr_unavailable")}
                              role="img"
                            >
                              <Warning className="size-2.5" aria-hidden="true" />
                            </MicroPill>
                          )}
                      </span>
                      {m.data_center && (
                        <span className="truncate text-[0.6875rem] text-muted-foreground">
                          {providerLabel(m, group)}
                        </span>
                      )}
                    </span>
                    <RankScore model={m} ranking={ranking} />
                    <Check
                      className={cn(
                        "size-3.5 shrink-0",
                        isSelected(m, group) ? "opacity-100" : "opacity-0",
                      )}
                    />
                  </button>
                  <span className={LINKS_COL}>
                    <ModelDetailsTip model={m} />
                  </span>
                </div>
              ))}
            </div>
          ))}
        </motion.div>
      </PopoverContent>
    </Popover>
  );
}

/** Is this a model that supports reasoning_effort? Trusts the LiteLLM catalog flag exclusively. */
export function modelSupportsThinking(modelValue: string, models?: CatalogModel[]): boolean {
  if (!modelValue || !models) return false;
  const hit = models.find((m) => m.value === modelValue);
  return hit?.supports_thinking ?? false;
}
