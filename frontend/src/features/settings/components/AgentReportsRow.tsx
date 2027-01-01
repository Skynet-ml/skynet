"use client";

import { engineCall } from "@/features/local-engine";
import type { ChatSettings } from "@/features/local-engine/types";
import { ManagedRow } from "@/features/managed-policy";
import { msg } from "@/shared/lib/messages";
import { Megaphone } from "@/shared/ui/icons";
import { PairedFields } from "@/shared/ui/paired-may";

import { useEngineSetting } from "../hooks/use-engine-setting";
import { PrefSelect } from "./PrefRows";

/** When a local agent may write a report of a problem. AnswerStreamingRow shows a failed read of the same settings. */
export function AgentReportsRow() {
  const engine = useEngineSetting<ChatSettings>("chatSettings", "get");
  if (!engine.shown || engine.failed) return null;
  const settings = engine.value;
  return (
    <PairedFields call="POST /local/engine/v1/chatSettings/change">
      <ManagedRow paths={["agentFeedback"]}>
        <PrefSelect<ChatSettings["agentReports"]>
          icon={Megaphone}
          label={msg("settings.chat.agent_reports")}
          description={msg("settings.chat.agent_reports.description")}
          value={settings && settings.agentReports}
          options={[
            { value: "off", label: msg("settings.chat.agent_reports.off") },
            { value: "on-request", label: msg("settings.chat.agent_reports.on_request") },
            { value: "auto", label: msg("settings.chat.agent_reports.auto") },
          ]}
          onChange={(agentReports) =>
            void engine.change({ ...settings!, agentReports }, () =>
              engineCall<ChatSettings>("chatSettings", "change", { agentReports }),
            )
          }
        />
      </ManagedRow>
    </PairedFields>
  );
}
