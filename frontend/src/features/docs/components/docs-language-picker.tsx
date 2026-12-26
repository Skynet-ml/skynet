"use client";

import * as React from "react";
import { EmptyState } from "@/shared/ui/empty-state";
import { Check, Translate } from "@/shared/ui/icons";
import { LOCALE_REGISTRY } from "@/shared/lib/locale";
import { cn } from "@/shared/lib/utils";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/primitives/popover";
import { SlidingHighlight } from "@/shared/ui/primitives/sliding-highlight";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import { DOCS_LOCALES, docsHref, type DocsLocale } from "../lib/nav";
import type { DocsChrome } from "../lib/chrome";

/** Strip combining marks + case so "francais" matches "français". */
function normalize(value: string): string {
  return value
    .normalize("NFD")
    .replace(/\p{Diacritic}/gu, "")
    .toLowerCase();
}

/**
 * The LoginView language picker (shared/ui/language-switcher.tsx) for the
 * docs. That switcher sets the app locale cookie; this one keeps the docs
 * rule that the URL picks the language, so a choice opens the same page in
 * that locale. It has no auto-detect row for the same reason.
 */
export function DocsLanguagePicker({
  slug,
  locale,
  chrome,
  inline = false,
  className,
}: {
  slug: string;
  locale: DocsLocale;
  chrome: DocsChrome;
  /** Borderless, 28px tall: a segment inside the header settings group. */
  inline?: boolean;
  className?: string;
}) {
  const [open, setOpen] = React.useState(false);
  const [query, setQuery] = React.useState("");
  const [highlight, setHighlight] = React.useState(0);
  const inputRef = React.useRef<HTMLInputElement>(null);
  const listRef = React.useRef<HTMLDivElement>(null);

  const current = LOCALE_REGISTRY[locale];

  const results = React.useMemo(() => {
    const q = normalize(query.trim());
    if (!q) return DOCS_LOCALES;
    return DOCS_LOCALES.filter((l) => {
      const entry = LOCALE_REGISTRY[l];
      return (
        normalize(entry.nativeName).includes(q) ||
        normalize(entry.englishName).includes(q) ||
        l.toLowerCase().includes(q)
      );
    });
  }, [query]);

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

  const choose = (next: DocsLocale) => {
    setOpen(false);
    // A full page load, not router.push: the root layout builds the shared UI
    // catalog from the docs URL only when it renders, and it does not render
    // again on a client navigation.
    if (next !== locale) window.location.assign(docsHref(slug, next));
  };

  const onKeyDown = (event: React.KeyboardEvent) => {
    // Focus can be on a row after Tab; the arrows leave it, so Space cannot press another row than the lit one.
    if (event.key === "ArrowDown") {
      event.preventDefault();
      inputRef.current?.focus();
      setHighlight((i) => Math.min(i + 1, results.length - 1));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      inputRef.current?.focus();
      setHighlight((i) => Math.max(i - 1, 0));
    } else if (event.key === "Enter") {
      event.preventDefault();
      const next = results[highlight];
      if (next) choose(next);
    }
  };

  return (
    <Popover modal open={open} onOpenChange={setOpen}>
      <Tooltip>
        <TooltipTrigger asChild>
          <PopoverTrigger asChild>
            <button
              type="button"
              aria-label={chrome.language}
              className={cn(
                // Inline matches the theme buttons beside it in the header group.
                inline
                  ? "inline-flex size-7 cursor-pointer items-center justify-center rounded text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/45"
                  : "inline-flex min-h-[44px] min-w-[44px] cursor-pointer items-center justify-center gap-1.5 rounded-lg border border-border/70 px-2 py-1 text-xs font-semibold text-foreground transition-colors duration-200 hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/45 lg:min-h-0 lg:min-w-0",
                className,
              )}
            >
              <Translate
                className={cn("size-3.5", !inline && "text-muted-foreground")}
                aria-hidden="true"
              />
              {!inline && <span dir={current.dir}>{current.nativeName}</span>}
            </button>
          </PopoverTrigger>
        </TooltipTrigger>
        <TooltipContent>
          {chrome.language}: <span dir={current.dir}>{current.nativeName}</span>
        </TooltipContent>
      </Tooltip>
      {/* The same panel, rows and sliding fill as the app's language menu. */}
      <PopoverContent
        align="end"
        className="bui-menu w-64 rounded-none border-border bg-card p-1.5 backdrop-blur-none"
        onKeyDown={onKeyDown}
      >
        <input
          ref={inputRef}
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder={chrome.languageSearch}
          dir="auto"
          aria-label={chrome.language}
          className="mb-1 w-full border-b border-border/60 bg-transparent p-2 text-sm text-foreground outline-none placeholder:text-muted-foreground/90"
        />
        <div ref={listRef} role="listbox" className="relative isolate max-h-72 overflow-y-auto edge-fade-y">
          {/* In the list, so the list clips the fill. The empty list has no fill: it would be taller than the text. */}
          {results.length > 0 && <SlidingHighlight />}
          {results.length === 0 ? (
            <EmptyState
              variant="compact"
              title={chrome.languageEmpty}
              className="gap-1 px-3 py-3"
            />
          ) : (
            results.map((l, i) => {
              const entry = LOCALE_REGISTRY[l];
              const selected = l === locale;
              return (
                <button
                  key={l}
                  type="button"
                  role="option"
                  // aria-selected marks the lit row, so the sliding fill follows it;
                  // aria-checked marks the language.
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
