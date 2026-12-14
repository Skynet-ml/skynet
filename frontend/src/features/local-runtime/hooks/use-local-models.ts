"use client";

import * as React from "react";
import { tI18n } from "@/shared/lib/i18n";
import { cachedHostedCatalog, getHostedModelCatalog } from "@/shared/lib/model-catalog";
import { isLocalMode } from "@/shared/lib/runtime-env";
import type { CatalogModel } from "@/shared/types/api";
import {
  isLocalModelRefusal,
  keyRetryDelayMs,
  replacedPickEffort,
  webAgentModel,
  webMenuModels,
  type MenuSide,
} from "../lib/local-models";

/**
 * The model id an agent request sends: the model the composer chip shows.
 * Both sides resolve the pick against the linked web account's catalog. The
 * Local side (`web` false) lists only its OpenRouter rows, which the Mac's
 * own backend runs; `openRouterOnly` narrows the Web side the same way.
 * Hosted builds send the composer's choice unchanged.
 */
export async function localAgentModel(
  model: string | null,
  web = false,
  openRouterOnly = false,
): Promise<string | null> {
  if (!isLocalMode()) return model;
  const catalog = await getHostedModelCatalog().catch(() => null);
  return webAgentModel(model, catalog?.models, openRouterOnly || !web);
}

/**
 * The effort an agent request sends with `sent`, the model localAgentModel
 * resolved for `pick`: the composer's effort, unless the menu hid or dropped
 * the pick and `sent` does not take that effort. Hosted builds send the
 * composer's effort unchanged.
 */
export function localAgentEffort(
  pick: string | null,
  effort: string | null,
  sent: string | null,
  _web = false,
): string | null {
  if (!isLocalMode()) return effort;
  return replacedPickEffort(effort, pick, sent, cachedHostedCatalog()?.models ?? null);
}

/**
 * The composer menu's models in the local build, for the side the turn runs
 * on. The Web side (`web`) lists the web account's catalog: Skynet credits and
 * the account's own keys. The Local side lists its OpenRouter rows. `pick` is
 * the saved model, which keeps a listed pick in the shortlist. Hosted builds
 * get undefined and keep the catalog.
 */
export function useLocalAgentMenuModels(
  pick: string | null,
  web: boolean,
  openRouterOnly = false,
): {
  models: CatalogModel[] | undefined;
  allModels: CatalogModel[] | undefined;
  side: MenuSide | undefined;
} {
  const local = isLocalMode();
  const [hostedModels, setHostedModels] = React.useState<CatalogModel[] | null>(
    () => cachedHostedCatalog()?.models ?? null,
  );
  const [hostedTries, setHostedTries] = React.useState(0);
  React.useEffect(() => {
    if (!local) return;
    let active = true;
    let retry: ReturnType<typeof setTimeout> | undefined;
    getHostedModelCatalog()
      .then((catalog) => {
        if (active) setHostedModels(catalog.models);
      })
      .catch(() => {
        if (active)
          retry = setTimeout(() => setHostedTries((n) => n + 1), keyRetryDelayMs(hostedTries));
      });
    return () => {
      active = false;
      clearTimeout(retry);
    };
  }, [local, hostedTries]);
  return React.useMemo(() => {
    if (!local) return { models: undefined, allModels: undefined, side: undefined };
    return {
      ...webMenuModels(hostedModels, pick, openRouterOnly || !web),
      side: web ? "web" : "local",
    };
  }, [local, web, hostedModels, pick, openRouterOnly]);
}

/**
 * The message for the local backend's no-model refusal, in the active locale,
 * or null for any other error code.
 */
export function localModelRefusalMessage(code: string | null | undefined): string | null {
  return code && isLocalModelRefusal(code) ? tI18n(code) : null;
}

/**
 * Formerly loaded the CLI list that a local chat role mapped its model onto.
 * The chat hook still calls it until its own change lands (SKY-1209), so it
 * stays as a hook that does nothing.
 */
export function useLocalStatus(): void {}
