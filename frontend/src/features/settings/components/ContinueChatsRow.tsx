"use client";

import { engineCall } from "@/features/local-engine";
import type { ChatSettings } from "@/features/local-engine/types";
import { ManagedRow } from "@/features/managed-policy";
import { msg } from "@/shared/lib/messages";
import { ArrowClockwise } from "@/shared/ui/icons";
import { PairedFields } from "@/shared/ui/paired-may";

import { useEngineSetting } from "../hooks/use-engine-setting";
import { EngineLoadFailed } from "./EngineLoadFailed";
import { PrefSwitch } from "./PrefRows";

/** Whether a local chat that a restart stopped continues by itself. Nothing without the engine. */
export function ContinueChatsRow() {
  const engine = useEngineSetting<ChatSettings>("chatSettings", "get");
  if (!engine.shown) return null;
  if (engine.failed)
    return <EngineLoadFailed busy={engine.refreshing} onRetry={() => void engine.reload()} />;
  const settings = engine.value;
  return (
    <PairedFields call="POST /local/engine/v1/chatSettings/change">
      <ManagedRow paths={["continueThreadsAfterServerUpdate"]}>
        <PrefSwitch
          icon={ArrowClockwise}
          label={msg("settings.chat.continue")}
          description={msg("settings.chat.continue.description")}
          checked={settings && settings.continueAfterRestart}
          onChange={(continueAfterRestart) =>
            void engine.change({ ...settings!, continueAfterRestart }, () =>
              engineCall<ChatSettings>("chatSettings", "change", { continueAfterRestart }),
            )
          }
        />
      </ManagedRow>
    </PairedFields>
  );
}
