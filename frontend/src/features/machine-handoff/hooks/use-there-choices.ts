import * as React from "react";

import { engineCall } from "@/features/local-engine";
import type {
  InteractionMode,
  ModelChoice,
  MovedChatApi,
  MovedChatState,
  PermissionMode,
} from "@/features/local-engine/types";

type Lists = Awaited<ReturnType<MovedChatApi["choices"]>>;
type Chosen = Pick<MovedChatState, "model" | "permissionMode" | "interactionMode">;

const ALL_MODES: readonly PermissionMode[] = ["approval-required", "auto-accept-edits", "auto", "full-access"];

const modelKey = ({ account, model, options = {} }: ModelChoice) =>
  JSON.stringify([account, model, Object.entries(options).sort(([a], [b]) => (a < b ? -1 : 1))]);

/**
 * The model and the modes that the next message to the chat on the other computer uses. As in T3, a pick stays here
 * until `apply`, which runs before the message and changes there only what differs.
 */
export function useThereChoices(chatId: string, there: Chosen) {
  const [lists, setLists] = React.useState<Lists | "loading" | "failed">("loading");
  const [picks, setPicks] = React.useState<Partial<Chosen>>({});
  const [attempt, setAttempt] = React.useState(0);
  React.useEffect(() => {
    let ended = false;
    setLists("loading");
    engineCall<Lists>("movedChat", "choices", chatId).then(
      (next) => void (ended || setLists(next)),
      () => void (ended || setLists("failed")),
    );
    return () => {
      ended = true;
    };
  }, [chatId, attempt]);

  // The other computer has the pick now. Without this, the pick would undo a later change that is made there.
  const open = Object.fromEntries(
    Object.entries(picks).filter(([key, value]) =>
      key === "model" ? modelKey(value as ModelChoice) !== modelKey(there.model) : value !== there[key as keyof Chosen],
    ),
  );
  if (Object.keys(open).length < Object.keys(picks).length) setPicks(open);

  const model = picks.model ?? there.model;
  const ready = typeof lists === "string" ? null : lists;
  const permissionModes = ready?.accounts.find(({ account }) => account === model.account)?.permissionModes ?? ALL_MODES;
  const wanted = picks.permissionMode ?? there.permissionMode;
  // Another CLI can lack the mode. T3 then takes the first one that it has, which is the strictest.
  const permissionMode = permissionModes.includes(wanted) ? wanted : (permissionModes[0] ?? wanted);
  const planMode = ready?.clis.find(({ account }) => account === model.account)?.planMode;
  const interactionMode: InteractionMode = planMode === false ? "default" : (picks.interactionMode ?? there.interactionMode);

  const apply = async () => {
    if (modelKey(model) !== modelKey(there.model)) await engineCall<void>("movedChat", "setModel", chatId, model);
    if (permissionMode !== there.permissionMode)
      await engineCall<void>("movedChat", "setPermissionMode", chatId, permissionMode);
    if (interactionMode !== there.interactionMode)
      await engineCall<void>("movedChat", "setInteractionMode", chatId, interactionMode);
  };
  return {
    lists,
    retry: () => setAttempt((count) => count + 1),
    model,
    permissionMode,
    permissionModes,
    interactionMode: planMode === true || interactionMode === "plan" ? interactionMode : null,
    onChange: (pick: Partial<Chosen>) => setPicks((all) => ({ ...all, ...pick })),
    apply,
  };
}
