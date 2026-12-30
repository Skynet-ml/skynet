"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall } from "@/features/local-engine";
import type { ModelChoice, ReviewGuideSettings as Settings } from "@/features/local-engine/types";
import {
  engineModelMenu,
  engineReady,
  PROVIDERS_CHANGED_EVENT,
  readEngineLists,
} from "@/features/local-runtime";
import { msg } from "@/shared/lib/messages";
import { ComposerModelMenu } from "@/shared/ui/agent";
import { Bone } from "@/shared/ui/skeleton";
import { changeGuideSettings, readGuideSettings, useGuideSettings } from "../lib/settings";
import { ReviewGuideSettings } from "./ReviewGuideSettings";

type Lists = NonNullable<Awaited<ReturnType<typeof readEngineLists>>>;
interface Models {
  lists: Lists;
  common: ModelChoice;
  choices: ReadonlyArray<{ account: string; models: readonly string[] }>;
}
const ignoreRetry = () => {};

async function save(change: Partial<Settings>): Promise<void> {
  if (!(await changeGuideSettings(change))) toast.error(msg("settings.upkeep.save_failed"));
}

/** The menu of the models that can write a guide. */
function GuideModelMenu({ model }: { model: ModelChoice | null }) {
  const [models, setModels] = React.useState<Models | null>(null);
  const [failed, setFailed] = React.useState(false);
  const [attempt, retry] = React.useReducer((count: number) => count + 1, 0);
  // The menu changes the model and the effort in one click, so each change starts from the last one.
  const wanted = React.useRef(model);
  React.useEffect(() => {
    wanted.current = model;
  }, [model]);
  React.useEffect(() => {
    let live = true;
    const load = async () => {
      setFailed(false);
      try {
        const [lists, { model: common, choices }] = await Promise.all([
          readEngineLists(),
          engineCall<{ model: ModelChoice; choices: Models["choices"] }>("textGeneration", "get"),
        ]);
        if (!live) return;
        if (lists) setModels({ lists, common, choices });
        else setFailed(true);
      } catch {
        if (live) setFailed(true);
      }
    };
    void load();
    return () => {
      live = false;
    };
  }, [attempt]);

  if (!models && !failed) return <Bone className="h-6 w-40" />;
  const menuOf = (current: ModelChoice) => engineModelMenu(models!.lists, models!.choices, current);
  const menu = models && menuOf(model ?? models.common);
  const change = (pick: (from: NonNullable<typeof menu>) => ModelChoice | null) => {
    if (!models) return;
    const next = pick(menuOf(wanted.current ?? models.common));
    if (!next || JSON.stringify(next) === JSON.stringify(wanted.current)) return;
    wanted.current = next;
    void save({ model: next });
  };
  return (
    <ComposerModelMenu
      models={menu?.models ?? []}
      allModels={menu?.models ?? []}
      side="local"
      cliModels={{ state: menu ? "ready" : "failed", onRetry: menu ? ignoreRetry : retry }}
      value={menu?.value ?? null}
      onChange={(value) => change((from) => (value ? from.choose(value, from.effort) : null))}
      effort={menu?.effort ?? null}
      onEffortChange={(effort) => change((from) => from.choose(from.value, effort))}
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
    <ReviewGuideSettings
      on={settings.enabled}
      onToggle={(enabled) => void save({ enabled })}
      modelMenu={<GuideModelMenu model={settings.model} />}
      instructions={settings.instructions}
      onInstructions={(instructions) => void save({ instructions })}
    />
  );
}
