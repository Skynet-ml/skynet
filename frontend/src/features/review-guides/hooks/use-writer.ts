import * as React from "react";

import { engineCall } from "@/features/local-engine";
import type { ModelChoice } from "@/features/local-engine/types";
import { providerOfEngineAccount } from "@/features/local-runtime";
import { runCliLabel } from "@/shared/lib/cli-providers";
import { useGuideSettings } from "../lib/settings";

export const cliName = (model: Pick<ModelChoice, "account">) =>
  runCliLabel(providerOfEngineAccount(model.account));

/** The model that writes the next guide. Without an own choice it is the model of the other texts. */
export function useGuideModel(): ModelChoice | null {
  const settings = useGuideSettings();
  const [common, setCommon] = React.useState<ModelChoice | null>(null);
  const needed = settings !== null && settings.model === null;
  React.useEffect(() => {
    if (!needed) return;
    let live = true;
    void engineCall<{ model: ModelChoice }>("textGeneration", "get")
      .then(({ model }) => live && setCommon(model))
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [needed]);
  return settings?.model ?? common;
}
