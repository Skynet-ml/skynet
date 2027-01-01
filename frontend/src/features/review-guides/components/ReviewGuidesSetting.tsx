"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, useEngineRead } from "@/features/local-engine";
import type { ModelChoice, ReviewGuideSettings as Settings, TextRules } from "@/features/local-engine/types";
import { engineReady, PROVIDERS_CHANGED_EVENT } from "@/features/local-runtime";
import { TextModelMenu, useTextModels } from "@/features/text-generation";
import { msg } from "@/shared/lib/messages";
import { PairedFields } from "@/shared/ui/paired-may";
import { changeGuideSettings, readGuideSettings, useGuideSettings } from "../lib/settings";
import { ReviewGuideSettings } from "./ReviewGuideSettings";

const readTextRules = () => engineCall<TextRules>("textGeneration", "rules");

async function save(change: Partial<Settings>): Promise<void> {
  if (!(await changeGuideSettings(change))) toast.error(msg("settings.upkeep.save_failed"));
}

/** The menu of the coding agents that can write a guide. Without a choice, the model for commits writes it. */
function GuideModelMenu({ model }: { model: ModelChoice | null }) {
  const models = useTextModels();
  const { data } = useEngineRead(readTextRules);
  return (
    <TextModelMenu
      source={models}
      choice={model}
      follows={data?.commitModel ?? null}
      readersOnly
      onChange={(next) => void save({ model: next })}
    />
  );
}

/** The rows with the engine's own settings. There are no rows while the engine is off. */
export function ReviewGuidesSetting() {
  const settings = useGuideSettings();
  const [off, setOff] = React.useState(true);
  React.useEffect(() => {
    let live = true;
    const load = async () => {
      try {
        if (!(await engineReady())) {
          if (live) setOff(true);
          return;
        }
        await readGuideSettings();
        if (live) setOff(false);
      } catch {
        if (live) setOff(true);
      }
    };
    const reload = () => void load();
    reload();
    window.addEventListener(PROVIDERS_CHANGED_EVENT, reload);
    return () => {
      live = false;
      window.removeEventListener(PROVIDERS_CHANGED_EVENT, reload);
    };
  }, []);
  if (off || !settings) return null;
  return (
    <PairedFields call="POST /local/engine/v1/reviewGuides/changeSettings">
      <ReviewGuideSettings
        on={settings.enabled}
        onToggle={(enabled) => void save({ enabled })}
        modelMenu={<GuideModelMenu model={settings.model} />}
        onModelReset={settings.model ? () => void save({ model: null }) : undefined}
        instructions={settings.instructions}
        onInstructions={(instructions) => void save({ instructions })}
      />
    </PairedFields>
  );
}
