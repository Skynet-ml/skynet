"use client";

import type { VoiceSource } from "@/features/local-engine/types";
import { COMPANY_NAMES } from "@/features/voice-input";
import { PrefSelect, PrefSwitch } from "@/shared/ui/pref-rows";
import { formatMsg, msg } from "@/shared/lib/messages";
import { Cloud, Code, Cpu, Gauge, SpeakerHigh } from "@/shared/ui/icons";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { READ_SPEEDS, type ReadAloudSettingsValue, type ReadSource, type SystemVoice } from "../types";
import { EngineVoiceRows } from "./EngineVoiceRows";
import { VoiceRow } from "./VoiceRow";

const DEFAULT = "default";
const SYSTEM = "system";
const COMPANIES = ["xai", "openrouter", "elevenlabs"] as const;

function sourceHint(source: ReadSource): string {
  if (source === "") return msg("read_aloud.source.system_hint");
  if (source === "engine") return msg("read_aloud.source.engine_hint");
  if (source === "openrouter") return msg("read_aloud.source.openrouter_hint");
  return formatMsg("read_aloud.source.company_hint", { company: COMPANY_NAMES[source] });
}

/** The rows of the Chat settings tab. */
export function ReadAloudSettings({
  settings,
  voices,
  sampling,
  onChange,
  onSample,
}: {
  settings: ReadAloudSettingsValue;
  voices: SystemVoice[];
  /** The short sample of the voice plays now. */
  sampling: boolean;
  onChange: (change: Partial<ReadAloudSettingsValue>) => void;
  /** Start or stop the sample. */
  onSample: (play: boolean) => void;
}) {
  const mayEngine = usePairedMay("POST /local/engine/v1/readAloud/voices");
  const mayCompany = usePairedMay("POST /local/engine/v1/speech/keys") && mayEngine;
  const names = [{ id: DEFAULT, name: msg("read_aloud.voice_default") }, ...voices];
  return (
    <>
      <PrefSwitch
        icon={SpeakerHigh}
        label={msg("read_aloud.setting")}
        description={msg(settings.source ? "read_aloud.setting_hint_source" : "read_aloud.setting_hint")}
        checked={settings.enabled}
        onChange={(enabled) => onChange({ enabled })}
      />
      {settings.enabled && (
        <>
          <PrefSelect
            icon={SpeakerHigh}
            label={msg("read_aloud.source")}
            description={sourceHint(settings.source)}
            value={settings.source || SYSTEM}
            options={[
              { value: SYSTEM, label: msg("read_aloud.source.system"), icon: Cpu },
              // The saved source stays in the list without its permission, or the select would be empty.
              ...(mayEngine || settings.source === "engine"
                ? [{ value: "engine", label: msg("speech.source.engine"), icon: Cpu }]
                : []),
              ...COMPANIES.filter((company) => mayCompany || company === settings.source).map((company) => ({
                value: company,
                label: COMPANY_NAMES[company],
                icon: Cloud,
              })),
            ]}
            onChange={(source) =>
              onChange({ source: source === SYSTEM ? "" : (source as VoiceSource) })
            }
          />
          {settings.source === "" ? (
            <VoiceRow
              hint={msg("read_aloud.voice_hint")}
              voices={names}
              value={settings.voice ?? DEFAULT}
              sampling={sampling}
              onSample={onSample}
              onPick={(id) => onChange({ voice: id === DEFAULT ? null : id })}
            />
          ) : (
            (settings.source === "engine" ? mayEngine : mayCompany) && (
              <EngineVoiceRows
                key={settings.source}
                source={settings.source}
                pick={settings.voices[settings.source]}
                sampling={sampling}
                onSample={onSample}
                onPick={(pick) =>
                  onChange({ voices: { ...settings.voices, [settings.source]: pick } })
                }
              />
            )
          )}
          <PrefSelect
            icon={Gauge}
            label={msg("read_aloud.speed")}
            description={msg("read_aloud.speed_hint")}
            value={String(settings.speed)}
            options={READ_SPEEDS.map((speed) => ({
              value: String(speed),
              // The two marks keep the sign after the number in Hebrew.
              label: `\u200e${speed}×\u200e`,
              icon: Gauge,
            }))}
            onChange={(value) =>
              onChange({ speed: READ_SPEEDS.find((speed) => String(speed) === value) ?? 1 })
            }
          />
          <PrefSwitch
            icon={Code}
            label={msg("read_aloud.skip_code")}
            description={msg("read_aloud.skip_code_hint")}
            checked={settings.skipCode}
            onChange={(skipCode) => onChange({ skipCode })}
          />
        </>
      )}
    </>
  );
}
