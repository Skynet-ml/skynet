"use client";

import * as React from "react";

import type { InteractionMode, ModelChoice, MovedChatApi, PermissionMode } from "@/features/local-engine/types";
import { CHAT_MODES } from "@/shared/lib/chat-mode";
import { msg } from "@/shared/lib/messages";
import { ListChecks } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";

import { ChatModeControl } from "./components/ChatModeControl";
import { TaskModelMenu } from "./components/engine-schedules/TaskModelMenu";
import { PERMISSION_MODES } from "./lib/engine-turn-input";

export type EngineChoiceLists = Awaited<ReturnType<MovedChatApi["choices"]>>;

/** The model and the modes of the next message to a chat on another computer. */
export default function EngineChoices({
  lists,
  retry,
  model,
  permissionMode,
  permissionModes,
  interactionMode,
  onChange,
}: {
  lists: EngineChoiceLists | "loading" | "failed";
  retry: () => void;
  model: ModelChoice;
  permissionMode: PermissionMode;
  /** The modes that the CLI of the model has. */
  permissionModes: readonly PermissionMode[];
  /** Null when the CLI has no plan mode. */
  interactionMode: InteractionMode | null;
  onChange: (pick: { model?: ModelChoice; permissionMode?: PermissionMode; interactionMode?: InteractionMode }) => void;
}) {
  const names = React.useMemo(
    () =>
      new Map(
        typeof lists === "string" ? [] : lists.accounts.flatMap(({ account, email }) => (email ? [[account, email]] : [])),
      ),
    [lists],
  );
  const planning = interactionMode === "plan";
  return (
    <div className="flex min-w-0 flex-wrap items-start gap-2">
      <TaskModelMenu lists={lists} retry={retry} names={names} model={model} onChange={(next) => onChange({ model: next })} />
      <ChatModeControl
        mode={CHAT_MODES.find((mode) => PERMISSION_MODES[mode] === permissionMode) ?? "supervised"}
        modes={CHAT_MODES.filter((mode) => permissionModes.includes(PERMISSION_MODES[mode]))}
        onChange={(mode) => onChange({ permissionMode: PERMISSION_MODES[mode] })}
      />
      {interactionMode && (
        <Button
          size="sm"
          variant={planning ? "secondary" : "ghost"}
          aria-pressed={planning}
          onClick={() => onChange({ interactionMode: planning ? "default" : "plan" })}
        >
          <ListChecks aria-hidden className="size-3.5" />
          {msg("agent.plan.mode")}
        </Button>
      )}
    </div>
  );
}
