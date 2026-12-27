"use client";

/** The kit's filter and search bar (SKY-1054): a text search over the row values and a "not labeled yet" filter. */

import * as React from "react";

import { formatMsg, msg } from "@/shared/lib/messages";

import type { KitState } from "./ComponentView";
import { SearchInput } from "@/shared/ui/search-input";

/**
 * Show the search field and the label filter.
 *
 * Args:
 *   kit: The view's state.
 */
export function FilterBar({ kit }: { kit: KitState }) {
  const searchId = React.useId();
  const left = kit.data.rows.length - kit.labeledCount;
  return (
    <div className="flex flex-col gap-2 @md:flex-row @md:items-center">
      <div className="min-w-0 flex-1">
        <label htmlFor={searchId} className="sr-only">
          {msg("artifacts.kit.filter.search")}
        </label>
        <SearchInput
          size="sm"
          onClear={() => kit.setFilter({ ...kit.filter, query: "" })}
          id={searchId}
          type="search"
          value={kit.filter.query}
          placeholder={msg("artifacts.kit.filter.search")}
          onChange={(event) => kit.setFilter({ ...kit.filter, query: event.target.value })}
        />
      </div>
      {/* With no label column, every row counts as unlabeled, so the filter means nothing. */}
      {kit.view.label_column && (
        <label className="flex shrink-0 items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={kit.filter.unlabeled}
            onChange={(event) => kit.setFilter({ ...kit.filter, unlabeled: event.target.checked })}
            className="size-4 accent-primary"
          />
          {formatMsg("artifacts.kit.filter.unlabeled", { n: left })}
        </label>
      )}
    </div>
  );
}
