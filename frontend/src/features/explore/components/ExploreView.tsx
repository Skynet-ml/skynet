"use client";

import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { Button } from "@/shared/ui/primitives/button";
import * as React from "react";
import { useSession } from "next-auth/react";
import {
  ClockCounterClockwise,
  FunnelX,
  MagnifyingGlassMinus,
  PaperPlaneTilt,
  Plus,
  SignIn,
  Warning,
} from "@/shared/ui/icons";
import { logSearchQuery } from "@/shared/lib/api";
import { newRunHref } from "@/shared/lib/generalist-flag";
import { msg, formatMsg } from "@/shared/lib/messages";
import { sessionIdentity } from "@/shared/lib/session-identity";
import { EmptyState } from "@/shared/ui/empty-state";
import { useListEntrance } from "@/shared/ui/list-motion";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { useWait } from "@/shared/hooks/use-wait";
import { cn } from "@/shared/lib/utils";
import { usePublicDashboard } from "../hooks/use-public-dashboard";
import { useFacetOptions } from "../hooks/use-facet-options";
import { FACET_LIMIT, FACET_LIMIT_MAX, FACET_LIMIT_STEP } from "../lib/facet-options";
import { DEFAULT_SIZE, useSemanticSearch } from "../hooks/use-semantic-search";
import { useRecentQueries } from "../hooks/use-recent-queries";
import { usePopularQueries } from "../hooks/use-popular-queries";
import { useResultKeyboardNav } from "../hooks/use-result-keyboard-nav";
import { ExploreSkeleton } from "./ExploreSkeleton";
import { SearchBar } from "./SearchBar";
import { FiltersDrawer, FilterSummary, type DrawerField } from "./FiltersDrawer";
import { ResultsList } from "./ResultsList";
import { ResultsToolbar } from "./ResultsToolbar";
import {
  exploreLayoutKey,
  ResultsPaneSkeleton,
  emptyExploreLayout,
  type ExploreResultsLayout,
} from "./ResultsSkeleton";
import { rememberLayout, useLayoutHint } from "@/shared/lib/layout-hint";
import { Pagination } from "./Pagination";

/**
 * Top-level /explore page rendering a single ranked-list view driven by one
 * shared search input and filter set, with corpus toggle and pagination.
 */
export function ExploreView() {
  const { data: session, status } = useSession();
  const sessionUser = sessionIdentity(session);
  const { points: rawPoints, loading: corpusLoading, error: corpusError } = usePublicDashboard();
  const points = Array.isArray(rawPoints) ? rawPoints : [];

  const { query, response, actions, appliedFilterCount, retry } = useSemanticSearch({
    sessionUser,
    sessionReady: status !== "loading",
  });
  // The filter panel (an aside beside the results on desktop, a sheet
  // below), the field expanded inside it (one at a time), that field's value
  // search, and how far its ranked list has been paged; search and paging
  // reset whenever a field or the panel closes so the next open starts from
  // the busiest values again.
  const filtersButtonRef = React.useRef<HTMLButtonElement>(null);
  const [drawerOpen, setDrawerOpen] = React.useState(false);
  const [openField, setOpenField] = React.useState<DrawerField | null>(null);
  const [facetQuery, setFacetQuery] = React.useState("");
  const [facetLimit, setFacetLimit] = React.useState(FACET_LIMIT);
  const onOpenFieldChange = React.useCallback((next: DrawerField | null) => {
    setOpenField(next);
    setFacetQuery("");
    setFacetLimit(FACET_LIMIT);
  }, []);
  const onFacetQueryChange = React.useCallback((next: string) => {
    setFacetQuery(next);
    setFacetLimit(FACET_LIMIT);
  }, []);
  const onShowMore = React.useCallback(
    () => setFacetLimit((limit) => Math.min(FACET_LIMIT_MAX, limit + FACET_LIMIT_STEP)),
    [],
  );
  const onDrawerOpenChange = React.useCallback((next: boolean) => {
    setDrawerOpen(next);
    if (!next) {
      setOpenField(null);
      setFacetQuery("");
      setFacetLimit(FACET_LIMIT);
      // The aside has no focus trap to hand focus back; the sheet's own
      // restore lands on the same button.
      filtersButtonRef.current?.focus();
    }
  }, []);
  // Only the facet dimensions are fetched; the date field has no values to list.
  const openDimension = openField === "date" ? null : openField;

  const { recent, push: pushRecent, clear: clearRecent } = useRecentQueries();

  // A query is recorded only when it leads to an opened optimization — a result
  // row clicked, or Enter pressed on a keyboard-highlighted row — never on a
  // bare Enter-to-search or debounced typing. Tying the signal to a click-through
  // keeps idle or mistyped queries out of recent and the trending counts. Recent
  // is personal and per-device, recorded for any corpus; trending is public-corpus
  // only and logged server-side. The consecutive-dedup ref guards against a
  // keyboard-open and the row's own click handler double-counting the same query.
  const lastLoggedRef = React.useRef("");
  const commitQuery = React.useCallback(
    (raw: string) => {
      const trimmed = raw.trim();
      if (!trimmed) return;
      pushRecent(trimmed);
      if (query.corpus !== "public") return;
      const normalized = trimmed.toLowerCase();
      if (normalized.length < 2 || normalized === lastLoggedRef.current) return;
      lastLoggedRef.current = normalized;
      logSearchQuery(trimmed);
    },
    [query.corpus, pushRecent],
  );

  const { activeIndex, onInputKeyDown } = useResultKeyboardNav(response.results, () =>
    commitQuery(query.text),
  );

  // The open field's values come from a per-corpus facets fetch so each tab
  // lists only the values it can filter to (a model private to "mine" never
  // shows under "public"); the backend caps the list and answers the value
  // search.
  const facetOptions = useFacetOptions(
    query.corpus,
    sessionUser,
    {
      models: query.models,
      optimizers: query.optimizers,
      dateFrom: query.dateFrom,
      dateTo: query.dateTo,
    },
    openDimension,
    facetQuery,
    facetLimit,
  );
  const canShowMore =
    facetLimit < FACET_LIMIT_MAX && facetOptions.total > facetOptions.options.length;
  // Popular searches for a blank field: real trending only — what people
  // actually searched (public corpus, logged server-side on explicit commit).
  // When the log has no data yet, this is empty and the section simply doesn't
  // render; showing nothing beats surfacing irrelevant filler.
  const trendingQueries = usePopularQueries();
  const popularSearches = React.useMemo<string[]>(
    () => trendingQueries.map((q) => q.query),
    [trendingQueries],
  );

  const corpusTotal = points.length;
  const isPublicCorpus = query.corpus === "public";
  // The dashed empty state only fires when the public corpus is genuinely
  // empty — we still want the corpus toggle visible so the user can pivot
  // to "Mine" without first creating a public job.
  const isTrulyEmpty = isPublicCorpus && !corpusLoading && !corpusError && corpusTotal === 0;
  React.useEffect(() => {
    if (isTrulyEmpty && status !== "loading") {
      rememberResults(emptyExploreLayout("public", query.size), sessionUser);
    }
  }, [isTrulyEmpty, status, query.size, sessionUser]);

  // The archive total only decides the empty state, so results never wait for it.
  const bones = status === "loading";
  const emptyStatePending =
    isPublicCorpus &&
    corpusLoading &&
    corpusTotal === 0 &&
    !response.loading &&
    !response.error &&
    !response.isActive &&
    response.results.length === 0;
  const wait = useWait({
    key: "explore-results",
    active: response.loading || emptyStatePending,
    // A second query or page can start while the first still loads.
    subject: JSON.stringify(query),
    failed: response.error !== null,
  });
  const waitProgress = <WaitProgress wait={wait} label={msg("explore.loading")} floating />;
  const viewRef = React.useRef<HTMLDivElement>(null);
  useListEntrance(
    viewRef,
    bones || emptyStatePending || (response.loading && response.results.length === 0),
    "#explore-results > li",
  );

  const filterSummary = (
    <FilterSummary
      models={query.models}
      optimizers={query.optimizers}
      dateFrom={query.dateFrom}
      dateTo={query.dateTo}
      onOpen={() => onDrawerOpenChange(true)}
      onClearAll={actions.clearFilters}
    />
  );

  // Until the session resolves we don't yet know the default corpus (mine when
  // signed in, public when anonymous); show the skeleton rather than briefly
  // mounting the wrong tab and flashing its results.
  if (bones) {
    return (
      <div className="relative" aria-busy="true">
        <ExploreSkeleton filterSummary={filterSummary} />
        {waitProgress}
      </div>
    );
  }

  const panelProps = {
    corpus: query.corpus,
    open: drawerOpen,
    onOpenChange: onDrawerOpenChange,
    openField,
    onOpenFieldChange,
    facetQuery,
    onFacetQueryChange,
    options: facetOptions.options,
    total: facetOptions.total,
    loading: facetOptions.loading,
    wait: facetOptions.wait,
    canShowMore,
    onShowMore,
    selectedModels: query.models,
    selectedOptimizers: query.optimizers,
    dateFrom: query.dateFrom,
    dateTo: query.dateTo,
    resultTotal: response.total,
    resultsLoading: response.loading,
    onChangeModels: actions.setModels,
    onChangeOptimizers: actions.setOptimizers,
    onChangeDateRange: actions.setDateRange,
    onClearAll: actions.clearFilters,
  };

  return (
    <>
      <div ref={viewRef} className="flex flex-col gap-1.5 pb-16">
        {isPublicCorpus && corpusError && (
          <div
            className="flex items-start gap-3 rounded-lg border border-border bg-accent-muted/50 px-4 py-3 text-xs text-foreground"
            role="status"
          >
            <Warning className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
            <span>{corpusError}</span>
          </div>
        )}

        <div className="flex flex-col gap-3">
          <SearchBar
            text={query.text}
            onSubmit={actions.setText}
            corpus={query.corpus}
            onCorpusChange={actions.setCorpus}
            signedIn={sessionUser.length > 0}
            filtersCount={appliedFilterCount}
            filtersOpen={drawerOpen}
            filtersButtonRef={filtersButtonRef}
            onOpenFilters={() => onDrawerOpenChange(!drawerOpen)}
            onClearFilters={actions.clearFilters}
            loading={response.loading}
            onResultKeyDown={onInputKeyDown}
            activeResultIndex={activeIndex}
            recentQueries={recent}
            onClearRecent={clearRecent}
            suggestions={isPublicCorpus ? popularSearches : []}
          />
          {filterSummary}
        </div>

        {isTrulyEmpty ? (
          <EmptyState
            icon={PaperPlaneTilt}
            iconWrap="tile"
            title={msg("explore.empty.title")}
            description={msg("explore.empty.hint")}
            action={{ label: msg("explore.empty.cta"), href: newRunHref(), icon: Plus }}
            className="pt-10"
          />
        ) : (
          <ListPane
            query={query}
            response={response}
            emptyStatePending={emptyStatePending}
            waitProgress={waitProgress}
            activeIndex={activeIndex}
            onRetry={retry}
            onSetPage={actions.setPage}
            onSetSort={actions.setSort}
            onClearAll={actions.clearAll}
            onClearQuery={() => actions.setText("")}
            onResultOpen={() => commitQuery(query.text)}
            hasFilters={appliedFilterCount > 0}
            sessionUser={sessionUser}
          />
        )}
      </div>

      <FiltersDrawer {...panelProps} />
    </>
  );
}

/** Keep a page's layout for the next skeleton of its corpus, and of the view when it opens there. */
function rememberResults(layout: ExploreResultsLayout & { corpus: string }, sessionUser: string) {
  rememberLayout(exploreLayoutKey(layout.corpus), layout);
  if (layout.corpus === (sessionUser ? "mine" : "public")) {
    rememberLayout(exploreLayoutKey("last"), layout);
  }
}

function ListPane({
  query,
  response,
  emptyStatePending,
  waitProgress,
  activeIndex,
  onRetry,
  onSetPage,
  onSetSort,
  onClearAll,
  onClearQuery,
  onResultOpen,
  hasFilters,
  sessionUser,
}: {
  query: ReturnType<typeof useSemanticSearch>["query"];
  response: ReturnType<typeof useSemanticSearch>["response"];
  emptyStatePending: boolean;
  waitProgress: React.ReactNode;
  activeIndex: number;
  onRetry: () => void;
  onSetPage: ReturnType<typeof useSemanticSearch>["actions"]["setPage"];
  onSetSort: ReturnType<typeof useSemanticSearch>["actions"]["setSort"];
  onClearAll: () => void;
  onClearQuery: () => void;
  onResultOpen: () => void;
  hasFilters: boolean;
  sessionUser: string;
}) {
  const remembered = useLayoutHint<ExploreResultsLayout>(exploreLayoutKey(query.corpus));
  const listRef = React.useRef<HTMLDivElement>(null);
  const shown = !response.loading && !response.error ? response.results : null;
  // No runs at all; an empty page behind filters says nothing about the next visit.
  const noRuns =
    shown?.length === 0 && response.total === 0 && !response.isActive && sessionUser.length > 0;
  React.useEffect(() => {
    if (noRuns) rememberResults(emptyExploreLayout(query.corpus, query.size), sessionUser);
  }, [noRuns, query.corpus, query.size, sessionUser]);
  React.useEffect(() => {
    const list = listRef.current;
    // A new visit starts on page 1 with no filters and the default order and size.
    const opens = query.page === 1 && query.sort === "recent" && query.size === DEFAULT_SIZE;
    if (!shown || !list || !opens || response.isActive) return;
    const lines = (el: Element | null) =>
      el ? Math.round(el.clientHeight / parseFloat(getComputedStyle(el).lineHeight)) : 0;
    rememberResults(
      {
        rows: [...list.querySelectorAll("#explore-results > li")].map((li) => [
          lines(li.querySelector("h3")),
          lines(li.querySelector("p")),
        ]),
        size: query.size,
        total: response.total,
        corpus: query.corpus,
      },
      sessionUser,
    );
  }, [
    shown,
    query.corpus,
    query.page,
    query.size,
    query.sort,
    response.total,
    response.isActive,
    sessionUser,
  ]);

  if (response.error) {
    return (
      <InlineErrorRow
        message={msg("explore.results.error")}
        className="mx-auto max-w-2xl items-center py-2"
        action={<RetryIconButton label={msg("settings.retry")} onClick={onRetry} />}
      />
    );
  }

  if (emptyStatePending || (response.loading && response.results.length === 0)) {
    return (
      <div className="relative" aria-busy="true">
        <ResultsPaneSkeleton layout={remembered} />
        {waitProgress}
      </div>
    );
  }

  if (!response.loading && response.results.length === 0) {
    // Distinct cases to keep the empty UI honest:
    //   1. Session-scoped (Mine/Shared) + signed out — no auth, no list to show
    //   2. Mine + no filters — user has zero jobs; clear-filters is misleading
    //   3. Shared + no filters — nothing has been shared with the user yet
    //   4. Otherwise — a real "no matches" state with clear-filters affordance
    const isMine = query.corpus === "mine";
    const isShared = query.corpus === "shared";
    if ((isMine || isShared) && !sessionUser) {
      return (
        <EmptyState
          variant="list"
          icon={SignIn}
          title={msg(
            isShared ? "explore.corpus.shared.signed_out" : "explore.corpus.mine.signed_out",
          )}
        />
      );
    }
    if (isMine && !response.isActive) {
      return (
        <EmptyState
          icon={PaperPlaneTilt}
          iconWrap="tile"
          title={msg("explore.corpus.mine.empty")}
          action={{ label: msg("explore.empty.cta"), href: newRunHref(), icon: Plus }}
          className="pt-10"
        />
      );
    }
    if (isShared && !response.isActive) {
      return (
        <EmptyState variant="list" title={msg("explore.corpus.shared.empty")} className="pt-10" />
      );
    }
    return (
      <EmptyState
        variant="list"
        icon={MagnifyingGlassMinus}
        title={formatMsg("explore.results.empty.title", { query: query.text || "—" })}
        description={msg("explore.results.empty.hint")}
      >
        {(query.text.trim().length > 0 || hasFilters) && (
          <div className="flex flex-wrap items-center justify-center gap-2">
            {query.text.trim().length > 0 && (
              <Button type="button" variant="outline" size="sm" onClick={onClearQuery}>
                <ClockCounterClockwise className="size-3.5" aria-hidden="true" />
                {msg("explore.results.empty.show_recent")}
              </Button>
            )}
            {hasFilters && (
              <Button type="button" variant="outline" size="sm" onClick={onClearAll}>
                <FunnelX className="size-3.5" aria-hidden="true" />
                {msg("explore.results.empty.clear_filters")}
              </Button>
            )}
          </div>
        )}
      </EmptyState>
    );
  }

  return (
    <div className="flex flex-col gap-2">
      <ResultsToolbar
        total={response.total}
        sort={query.sort}
        onSortChange={onSetSort}
        hasQuery={query.text.trim().length > 0}
      />
      <div className="relative" aria-busy={response.loading}>
        {response.loading && waitProgress}
        <div
          ref={listRef}
          className={cn(
            "border-t border-border/55 transition-opacity duration-200",
            response.loading && "opacity-50",
          )}
        >
          <ResultsList
            results={response.results}
            highlight={query.text}
            searchType={response.searchType}
            activeIndex={activeIndex}
            onResultOpen={onResultOpen}
          />
        </div>
      </div>
      <Pagination
        page={query.page}
        size={query.size}
        total={response.total}
        onPageChange={onSetPage}
        busy={response.loading}
      />
    </div>
  );
}
