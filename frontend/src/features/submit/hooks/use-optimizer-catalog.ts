import { useCallback, useEffect, useRef, useState } from "react";

import { getOptimizerCatalog } from "@/shared/lib/api";
import type { ApiSource } from "@/shared/lib/api-route";
import { isLocalMode } from "@/shared/lib/runtime-env";
import type { DataMode, OptimizerCatalogResponse } from "@/shared/types/unified-run";

/** The optimizers of the server that the run uses, and whether each one can run there. */
export function useOptimizerCatalog(mode: DataMode | null, runSource: ApiSource) {
  const [catalogEntry, setCatalogEntry] = useState<{
    source: ApiSource;
    catalog: OptimizerCatalogResponse;
  } | null>(null);
  const optimizerCatalog = catalogEntry?.source === runSource ? catalogEntry.catalog : null;
  const [optimizerCatalogLoading, setOptimizerCatalogLoading] = useState(false);
  const [catalogFailedOn, setCatalogFailedOn] = useState<ApiSource | null>(null);
  const [catalogLoads, setCatalogLoads] = useState(0);
  const reloadCatalog = useCallback(() => setCatalogLoads((count) => count + 1), []);
  const loadRunning = useRef(false);
  useEffect(() => {
    if (!mode) return;
    loadRunning.current = true;
    const controller = new AbortController();
    setOptimizerCatalogLoading(true);
    setCatalogFailedOn(null);
    getOptimizerCatalog(mode, controller.signal, runSource)
      .then((catalog) => {
        if (!controller.signal.aborted) setCatalogEntry({ source: runSource, catalog });
      })
      // The Web choice states this failure and offers a retry.
      .catch(() => {
        if (!controller.signal.aborted) setCatalogFailedOn(runSource);
      })
      .finally(() => {
        if (controller.signal.aborted) return;
        loadRunning.current = false;
        setOptimizerCatalogLoading(false);
      });
    return () => {
      controller.abort();
      loadRunning.current = false;
    };
  }, [mode, runSource, catalogLoads]);

  // The user starts Docker in another window, so an unavailable option can work when they come back.
  const canChange =
    mode !== null &&
    runSource === "local" &&
    isLocalMode() &&
    Boolean(optimizerCatalog?.options.some((option) => !option.available));
  useEffect(() => {
    if (!canChange) return;
    const onVisible = () => {
      // One return to the window can send both events, and the server finishes each check it starts.
      if (document.visibilityState !== "visible" || loadRunning.current) return;
      loadRunning.current = true;
      reloadCatalog();
    };
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("focus", onVisible);
    return () => {
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("focus", onVisible);
    };
  }, [canChange, reloadCatalog]);

  return { optimizerCatalog, optimizerCatalogLoading, catalogFailedOn, reloadCatalog };
}
