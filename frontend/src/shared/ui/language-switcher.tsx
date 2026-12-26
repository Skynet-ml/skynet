"use client";

import { EmptyState } from "@/shared/ui/empty-state";
import * as React from "react";
import { CaretDown, Check, MagicWand, Translate } from "@/shared/ui/icons";
import { LOCALES, LOCALE_REGISTRY, type Locale } from "@/shared/lib/locale";
import { msg } from "@/shared/lib/messages";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import { useLocale } from "@/shared/providers/locale-provider";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/primitives/popover";
import { selectTriggerClass } from "@/shared/ui/primitives/select";
import { SlidingHighlight } from "@/shared/ui/primitives/sliding-highlight";

/** The highlight position of the "auto" row, above the languages. */
const AUTO_ROW = -1;

/** Strip combining marks + case so "francais" matches "français". */
function normalize(value: string): string {
  return value
    .normalize("NFD")
    .replace(/\p{Diacritic}/gu, "")
    .toLowerCase();
}

/**
 * Searchable language combobox. Replaces the old he/en segmented toggle in the
 * same header slot: the trigger shows the active locale's endonym, and the
 * popover lists every registry locale (endonym + dimmed English name) filtered
 * by a diacritic-insensitive search over endonym, English name, and tag. Each
 * row renders in its own writing direction so RTL endonyms read correctly, and its name
 * hugs the row's start edge, so both lines of a row share it. The
 * actual switch — cookie write + reload — stays in LocaleProvider.
 */
export function LanguageSwitcher({ className }: { className?: string }) {
  const { locale, setLocale, isAuto, resetToAuto } = useLocale();
  const [open, setOpen] = React.useState(false);
  const [query, setQuery] = React.useState("");
  const [highlight, setHighlight] = React.useState(0);
  const inputRef = React.useRef<HTMLInputElement>(null);
  const listRef = React.useRef<HTMLDivElement>(null);

  const current = LOCALE_REGISTRY[locale];

  const results = React.useMemo(() => {
    const q = normalize(query.trim());
    if (!q) return LOCALES;
    return LOCALES.filter((l) => {
      const entry = LOCALE_REGISTRY[l];
      return (
        normalize(entry.nativeName).includes(q) ||
        normalize(entry.englishName).includes(q) ||
        l.toLowerCase().includes(q)
      );
    });
  }, [query]);

  const showAuto = !query.trim();

  React.useEffect(() => {
    setHighlight(0);
  }, [query]);

  React.useEffect(() => {
    listRef.current
      ?.querySelectorAll<HTMLElement>("[role=option]")
      [highlight]?.scrollIntoView({ block: "nearest" });
  }, [highlight]);

  React.useEffect(() => {
    if (!open) return;
    setQuery("");
    const id = window.requestAnimationFrame(() => inputRef.current?.focus());
    return () => window.cancelAnimationFrame(id);
  }, [open]);

  const choose = (next: Locale) => {
    setOpen(false);
    setLocale(next);
  };

  const chooseAuto = () => {
    setOpen(false);
    resetToAuto();
  };

  const onKeyDown = (event: React.KeyboardEvent) => {
    // Focus can be on a row after Tab; the arrows leave it, so Space cannot press another row than the lit one.
    if (event.key === "ArrowDown") {
      event.preventDefault();
      inputRef.current?.focus();
      // A search with no result keeps 0, as -1 is the "auto" row.
      setHighlight((i) => Math.max(0, Math.min(i + 1, results.length - 1)));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      inputRef.current?.focus();
      setHighlight((i) => Math.max(i - 1, showAuto ? AUTO_ROW : 0));
    } else if (event.key === "Enter") {
      event.preventDefault();
      const next = results[highlight];
      if (highlight === AUTO_ROW) chooseAuto();
      else if (next) choose(next);
    }
  };

  // modal: the switcher also lives inside the settings dialog, whose scroll
  // lock swallows wheel events on anything portaled outside it. A modal
  // popover installs its own lock, which takes over and lets the list scroll.
  return (
    <Popover modal open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label={msg("shared.language.switch_aria")}
          // PopoverTrigger sets data-state=open, so the select's open style applies.
          className={cn(
            selectTriggerClass,
            "h-9 min-h-[44px] min-w-[44px] gap-1.5 px-2.5 lg:min-h-0 lg:min-w-0",
            className,
          )}
        >
          <Translate className="size-3.5" aria-hidden="true" />
          <span dir={current.dir} className="flex-1 text-start">
            {current.nativeName}
          </span>
          <CaretDown
            aria-hidden="true"
            className="size-3.5 opacity-50 transition-[transform,opacity] duration-120 ease-[cubic-bezier(0.2,0.8,0.2,1)] group-hover/select-trigger:opacity-80 group-data-[state=open]/select-trigger:rotate-180 group-data-[state=open]/select-trigger:opacity-80 motion-reduce:transition-none"
          />
        </button>
      </PopoverTrigger>
      {/* The same panel as the app's menus: square card, unroll from the
          trigger side (`.bui-menu`) and one sliding fill on the lit row. */}
      <PopoverContent
        align="end"
        sideOffset={6}
        className="bui-menu relative isolate w-64 rounded-none border-border bg-card p-1.5 backdrop-blur-none"
        onKeyDown={onKeyDown}
      >
        <SlidingHighlight />
        <input
          ref={inputRef}
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder={msg("shared.language.search_placeholder")}
          // An empty "auto" field puts the caret on the left in Hebrew.
          dir={query ? "auto" : getActiveDir()}
          aria-label={msg("shared.language.switch_aria")}
          className="mb-1 w-full border-b border-border/60 bg-transparent p-2 text-sm text-foreground outline-none placeholder:text-muted-foreground/90"
        />
        {showAuto && (
          <button
            type="button"
            role="option"
            aria-selected={highlight === AUTO_ROW}
            aria-checked={isAuto}
            onMouseMove={() => setHighlight(AUTO_ROW)}
            onFocus={() => setHighlight(AUTO_ROW)}
            onClick={chooseAuto}
            className="mb-1 flex w-full cursor-pointer items-center gap-2 p-2 text-start outline-none"
          >
            <MagicWand className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
            <span className="flex min-w-0 flex-1 flex-col">
              <span className="truncate text-sm text-foreground">
                {msg("shared.language.auto_detect")}
              </span>
              {isAuto && (
                <span dir={current.dir} className="max-w-full self-start truncate text-[0.6875rem] text-muted-foreground">
                  {current.nativeName}
                </span>
              )}
            </span>
            {isAuto && <Check className="size-4 shrink-0 text-primary" aria-hidden="true" />}
          </button>
        )}
        <div ref={listRef} role="listbox" className="max-h-72 overflow-y-auto">
          {results.length === 0 ? (
            <EmptyState
              variant="compact"
              title={msg("shared.language.no_results")}
              className="gap-1 px-3 py-3"
            />
          ) : (
            results.map((l, i) => {
              const entry = LOCALE_REGISTRY[l];
              const selected = !isAuto && l === locale;
              return (
                <button
                  key={l}
                  type="button"
                  role="option"
                  // aria-selected marks the lit row, as in the composer lists, so
                  // the sliding fill follows it; aria-checked marks the language.
                  aria-selected={i === highlight}
                  aria-checked={selected}
                  onMouseMove={() => setHighlight(i)}
                  onFocus={() => setHighlight(i)}
                  onClick={() => choose(l)}
                  className="flex w-full cursor-pointer items-center gap-2 p-2 text-start outline-none"
                >
                  <span className="flex min-w-0 flex-1 flex-col">
                    <span dir={entry.dir} className="max-w-full self-start truncate text-sm text-foreground">
                      {entry.nativeName}
                    </span>
                    <span className="truncate text-[0.6875rem] text-muted-foreground">
                      {entry.englishName}
                    </span>
                  </span>
                  {selected && (
                    <Check className="size-4 shrink-0 text-primary" aria-hidden="true" />
                  )}
                </button>
              );
            })
          )}
        </div>
      </PopoverContent>
    </Popover>
  );
}
