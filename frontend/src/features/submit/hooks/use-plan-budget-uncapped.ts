"use client";

import { useEffect, useRef } from "react";

import { followDefaultLimit, planBudgetUncapped } from "../lib/budget-limit";

/**
 * Keep the money "No limit" in step with where the run goes. A This Mac run
 * charges no managed spend, so its money budget stays uncapped; a switch back
 * to Remote gives back the limit this took, and keeps a "No limit" the user
 * chose. The wizard provider calls it, so it holds whichever step is on
 * screen, also after a reload, which mounts only the current step.
 *
 * Args:
 *   planBudget: The run goes to this Mac and uses the CLI plan shares.
 *   uncapped: The setup's money "No limit" (the slice mirror, which is right
 *     from the first render of a reload, before the server budget is restored).
 *   forced: The "No limit" was set by this hook, not by the user.
 *   setBudgetUncapped: Writes "No limit" to the server budget and the slice.
 *   patchOptimizer: Writes the forced flag to the slice.
 *   limit: The setup's spending limit (the slice mirror), or null while unset.
 *   startingLimit: The default limit the limit card would fill.
 *   setMaxCostCents: Writes the limit to the server budget and the slice.
 *   limitSeen: The limit had a value at some point since the page loaded.
 *   limitSet: The saved setup's limit had a value once, also before a reload.
 */
export function usePlanBudgetUncapped(
  planBudget: boolean,
  uncapped: boolean,
  forced: boolean,
  setBudgetUncapped: (uncapped: boolean) => void,
  patchOptimizer: (patch: { budgetUncappedForced?: boolean; limitSet?: boolean }) => void,
  limit: number | null,
  startingLimit: number,
  setMaxCostCents: (cents: number | null) => void,
  limitSeen: boolean,
  limitSet: boolean,
): void {
  const writtenRef = useRef<number | null>(null);
  // limitSeen starts false on a reload, so the setup keeps it for the next page load.
  useEffect(() => {
    if (limitSeen && !limitSet) patchOptimizer({ limitSet: true });
  }, [limitSeen, limitSet, patchOptimizer]);
  useEffect(() => {
    const next = planBudgetUncapped(planBudget, uncapped, forced, limit, startingLimit, limitSeen || limitSet);
    if (!next) {
      const follow = followDefaultLimit(writtenRef.current, limit, startingLimit, uncapped);
      writtenRef.current = follow.written;
      if (follow.limit != null) setMaxCostCents(follow.limit);
      return;
    }
    if (next.limit != null) {
      writtenRef.current = next.limit;
      setMaxCostCents(next.limit);
    }
    if (next.uncapped !== uncapped) setBudgetUncapped(next.uncapped);
    patchOptimizer({ budgetUncappedForced: next.forced });
  }, [
    planBudget,
    uncapped,
    forced,
    limit,
    startingLimit,
    limitSeen,
    limitSet,
    setBudgetUncapped,
    patchOptimizer,
    setMaxCostCents,
  ]);
}
