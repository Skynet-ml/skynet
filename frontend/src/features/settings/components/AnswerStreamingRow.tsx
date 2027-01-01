"use client";

import { engineCall } from "@/features/local-engine";
import type { ChatSettings } from "@/features/local-engine/types";
import { ManagedRow } from "@/features/managed-policy";
import { msg } from "@/shared/lib/messages";
import { TextAlignLeft } from "@/shared/ui/icons";
import { PairedFields } from "@/shared/ui/paired-may";

import { useEngineSetting } from "../hooks/use-engine-setting";
import { EngineLoadFailed } from "./EngineLoadFailed";
import { PrefSelect } from "./PrefRows";

/** Whether an answer of a local agent shows by finished paragraphs or whole. Nothing without the engine. */
export function AnswerStreamingRow() {
  const engine = useEngineSetting<ChatSettings>("chatSettings", "get");
  if (!engine.shown) return null;
  if (engine.failed)
    return <EngineLoadFailed busy={engine.refreshing} onRetry={() => void engine.reload()} />;
  const settings = engine.value;
  return (
    <PairedFields call="POST /local/engine/v1/chatSettings/change">
      <ManagedRow paths={["responseStreamingMode"]}>
        <PrefSelect<ChatSettings["responseStreaming"]>
          icon={TextAlignLeft}
          label={msg("settings.chat.streaming")}
          description={msg("settings.chat.streaming.description")}
          value={settings && settings.responseStreaming}
          options={[
            { value: "paragraph", label: msg("settings.chat.streaming.paragraph") },
            { value: "turn", label: msg("settings.chat.streaming.turn") },
          ]}
          onChange={(responseStreaming) =>
            void engine.change({ ...settings!, responseStreaming }, () =>
              engineCall<ChatSettings>("chatSettings", "change", { responseStreaming }),
            )
          }
        />
      </ManagedRow>
    </PairedFields>
  );
}
