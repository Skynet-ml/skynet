"use client";

import * as React from "react";

import { engineCall } from "@/features/local-engine";
import type { ModelChoice } from "@/features/local-engine/types";
import { PROVIDERS_CHANGED_EVENT } from "@/features/local-runtime";
import { ManagedRow } from "@/features/managed-policy";
import { msg } from "@/shared/lib/messages";
import { ArrowsClockwise, Robot, type Icon } from "@/shared/ui/icons";
import { Switch } from "@/shared/ui/primitives/switch";
import { SettingsRow } from "@/shared/ui/settings-row";
import { useSavedRules } from "../hooks/use-saved-rules";
import type { TextModelsState } from "../hooks/use-text-models";
import { LoadFailed } from "./LoadFailed";
import { TextModelMenu } from "./TextModelMenu";

type Saved = { model: ModelChoice | null };

const same = (_: Saved, next: Saved): Saved => next;

/** A model for new chats that the user can switch on. It starts with the model of the short texts. */
function ChatModelRow({
  icon,
  label,
  description,
  policy,
  source,
  read,
  save,
}: {
  icon: Icon;
  label: string;
  description: string;
  /** The engine's name of the setting, for the organization's policy. */
  policy: string;
  source: TextModelsState;
  read: () => Promise<Saved>;
  save: (model: ModelChoice | null) => Promise<unknown>;
}) {
  const { shown, value, failed, refreshing, reload, change } = useSavedRules(read, same, async (next: Saved) => {
    await save(next.model);
    window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT));
    return next;
  });
  // A chat runs with each CLI, also with one that writes no short texts.
  const chats = React.useMemo<TextModelsState>(() => {
    const { models } = source;
    if (!models) return source;
    const choices = models.lists.clis.map((cli) => ({ account: cli.account, models: cli.models.map(({ id }) => id) }));
    return { ...source, models: { ...models, choices } };
  }, [source]);
  if (!shown) return null;
  if (failed) return <LoadFailed busy={refreshing} onRetry={() => void reload()} />;
  if (!value) return null;
  const { model } = value;
  const start = source.models?.common;
  return (
    <ManagedRow paths={[policy]}>
      <div className="border-b border-border/40 last:border-b-0">
        <SettingsRow inline={!model} icon={icon} label={label} description={description}>
          {model && (
            <TextModelMenu
              source={chats}
              choice={model}
              follows={null}
              agentsOnly
              onChange={(next) => void change({ model: next })}
            />
          )}
          <Switch
            checked={model !== null}
            disabled={!model && !start}
            aria-label={label}
            onCheckedChange={(on) => void change({ model: (on && start) || null })}
          />
        </SettingsRow>
      </div>
    </ManagedRow>
  );
}

const readFallback = async (): Promise<Saved> => ({
  model: (await engineCall<{ fallbackModel?: ModelChoice | null }>("models", "preferences")).fallbackModel ?? null,
});
const saveFallback = (model: ModelChoice | null) => engineCall("models", "setFallback", model);

/** The model of new chats while the account of the default model has no usage left. */
export function FallbackModelRow({ source }: { source: TextModelsState }) {
  return (
    <ChatModelRow
      icon={ArrowsClockwise}
      label={msg("chat_models.fallback")}
      description={msg("chat_models.fallback_more")}
      policy="fallbackModelSelection"
      source={source}
      read={readFallback}
      save={saveFallback}
    />
  );
}

/** The model of new chats in one project. */
export function ProjectModelRow({ folder, source }: { folder: string; source: TextModelsState }) {
  const read = React.useCallback(
    async (): Promise<Saved> => ({ model: await engineCall<ModelChoice | null>("projects", "defaultModel", folder) }),
    [folder],
  );
  return (
    <ChatModelRow
      icon={Robot}
      label={msg("chat_models.project")}
      description={msg("chat_models.project_more")}
      policy="defaultModelSelection"
      source={source}
      read={read}
      save={(model) => engineCall("projects", "setDefaultModel", { folder, model })}
    />
  );
}
