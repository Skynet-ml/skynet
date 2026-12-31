"use client";

import * as React from "react";
import { toast } from "react-toastify";
import { engineCall } from "@/features/local-engine";
import type { ModelChoice, ModelsApi } from "@/features/local-engine/types";
import { engineReady, providerOfEngineAccount, PROVIDERS_CHANGED_EVENT, useDefaultModel } from "@/features/local-runtime";
import { linkedModel, takeLinkedModel } from "@/features/prompt-links";
import { DRAFT_KEY_PREFIX, draftStorage } from "@/shared/lib/composer-draft-storage";
import { formatMsg } from "@/shared/lib/messages";

// A sign-out clears it with the drafts.
const PICK_KEY = `${DRAFT_KEY_PREFIX}new-chat-model`;

/** Keep the model that the user picked in the empty new chat; null forgets it. Blocked storage keeps nothing. */
function keepPick(model: string | null): void {
  try {
    if (model) draftStorage()?.setItem(PICK_KEY, model);
    else draftStorage()?.removeItem(PICK_KEY);
  } catch {
    // The pick then lasts only until a reload.
  }
}

function keptPick(): string | null {
  try {
    return draftStorage()?.getItem(PICK_KEY) ?? null;
  } catch {
    return null;
  }
}

/** The fallback model that a new chat starts with, because `account` has no usage left. */
export interface NewChatFallback {
  readonly model: string;
  readonly account: string;
  readonly resetsAt: string | null;
  /** The model that the chat gets when the account has usage; null when it is not known. */
  readonly usual: string | null;
}

const menuModel = (choice: ModelChoice) => `${providerOfEngineAccount(choice.account)}/${choice.model}`;

interface StartModel {
  folder: string | null;
  model: string | null;
  fallback: NewChatFallback | null;
}

async function readStartModel(folder: string | null, general: string | null): Promise<StartModel> {
  if (!(await engineReady())) return { folder, model: general, fallback: null };
  // The engine takes no folder as "no project"; it refuses a null folder.
  const { model, usedUp } = await engineCall<Awaited<ReturnType<ModelsApi["forNewChat"]>>>(
    "models",
    "forNewChat",
    ...(folder ? [folder] : []),
  );
  if (!model || !usedUp) return { folder, model: model && menuModel(model), fallback: null };
  const own = folder
    ? await engineCall<ModelChoice | null>("projects", "defaultModel", folder).catch(() => null)
    : null;
  const usual = own ? menuModel(own) : general;
  return { folder, model: menuModel(model), fallback: { ...usedUp, model: menuModel(model), usual } };
}

/** The model that a new chat in `folder` starts with; undefined until the engine answers for this folder. */
function useStartModel(chat: string | null, folder: string | null): StartModel | undefined {
  const general = useDefaultModel();
  const [start, setStart] = React.useState<StartModel>();
  React.useEffect(() => {
    if (!chat || general === undefined) return;
    let last = 0;
    const load = () => {
      const turn = ++last;
      readStartModel(folder, general).then(
        (next) => turn === last && setStart(next),
        // An engine that cannot say it still has the general default.
        () => turn === last && setStart({ folder, model: general, fallback: null }),
      );
    };
    load();
    window.addEventListener(PROVIDERS_CHANGED_EVENT, load);
    return () => {
      last = -1;
      window.removeEventListener(PROVIDERS_CHANGED_EVENT, load);
    };
  }, [chat, folder, general]);
  return start?.folder === folder ? start : undefined;
}

/**
 * Give each new chat its first model: the one of the prompt link that opened it, else the default of its project
 * or of the user. Returns the fallback model while the chat has it in place of that default.
 * A model that the user picks in the chat stays, also after a reload of the page. A model that this Mac does not list is not used.
 */
export function useNewChatModel({
  chat,
  folder,
  models,
  model,
  choose,
}: {
  /** The key of the empty new chat on screen; null for any other chat. */
  chat: string | null;
  /** The project folder of the chat; null without one. */
  folder: string | null;
  /** The models of the menu; null until they are known. */
  models: ReadonlyArray<{ value: string; label: string }> | null;
  model: string | null;
  choose: (model: string) => void;
}): NewChatFallback | null {
  const start = useStartModel(chat, folder);
  const standard = start?.model;
  // `model` is what the chat has without a pick of the user; undefined after a link chose it. `first` is what it opened with.
  const seen = React.useRef<{
    chat: string;
    model: string | null | undefined;
    first?: string | null;
    standard?: string | null;
  } | null>(null);
  const apply = React.useEffectEvent(() => {
    // Only the empty chat that was on screen at a reload keeps its pick: not the next new chat.
    if (seen.current && seen.current.chat !== chat) keepPick(null);
    if (!chat) return;
    if (seen.current?.chat !== chat) seen.current = { chat, model, first: model };
    if (!models || standard === undefined) return;
    const now = seen.current;
    const link = takeLinkedModel();
    if (link) {
      const found = linkedModel(models, link);
      if (found) {
        seen.current = { chat, model: undefined, standard };
        keepPick(found);
        choose(found);
        return;
      }
      toast.info(
        formatMsg("prompt_links.model_missing", { model: `\u2068${[link.cli, link.model].filter(Boolean).join(" · ")}\u2069` }),
      );
    }
    if (now.model !== model) {
      keepPick(model);
      return;
    }
    if (now.standard === undefined) {
      const kept = keptPick();
      if (kept && models.some(({ value }) => value === kept)) {
        seen.current = { chat, model: undefined, standard };
        if (kept !== model) choose(kept);
        return;
      }
    }
    if (now.standard === standard) return;
    now.standard = standard;
    // Without a default, the model of the project that the chat left must not stay.
    const next = standard && models.some(({ value }) => value === standard) ? standard : now.first;
    if (!next) return;
    now.model = next;
    if (next !== model) choose(next);
  });
  React.useEffect(() => apply(), [chat, models, model, standard]);
  return chat && start?.fallback?.model === model ? start.fallback : null;
}
