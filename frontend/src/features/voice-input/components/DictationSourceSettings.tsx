"use client";

import * as React from "react";

import { engineCall, useEngineRead } from "@/features/local-engine";
import type { SpeechCompany, SpeechEngine, SpeechKeepLoaded } from "@/features/local-engine/types";
import { setDevicePrefs, useDevicePrefs, type DictationSource } from "@/shared/lib/device-prefs";
import { PairedFields } from "@/shared/ui/paired-may";
import { formatMsg, msg } from "@/shared/lib/messages";
import { languageName } from "@/shared/ui/agent/local-dictation";
import { Clock, Cloud, Cpu, Microphone, Translate } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { PrefSelect, PrefSwitch } from "@/shared/ui/pref-rows";
import { Button } from "@/shared/ui/primitives/button";
import { SETTINGS_DESCRIPTION_CLASS } from "@/shared/ui/settings-row";
import { usePairedMay } from "@/shared/hooks/use-paired-may";

import { COMPANY_LANGUAGES, COMPANY_NAMES, sourceHint } from "../lib";
import { useSpeechChange } from "../use-speech-change";
import { CompanyKeyRow } from "./CompanyKeyRow";
import { SpeechModelList } from "./SpeechModelList";

const OWN = "own";
const AUTO = "auto";
const POLL_MS = 1000;
const KEEP_LOADED: SpeechKeepLoaded[] = [
  "immediately",
  "min_2",
  "min_5",
  "min_10",
  "min_15",
  "hour_1",
  "never",
];
const readKeys = () => engineCall<Record<SpeechCompany, boolean>>("speech", "keys");
const readEngine = () => engineCall<SpeechEngine>("speech", "engine");
const readRouterModels = () =>
  engineCall<Array<{ id: string; name: string }>>("speech", "openRouterModels");

function LoadFailed({ retry }: { retry: () => Promise<void> }) {
  return (
    <InlineErrorRow
      className="my-2"
      message={msg("settings.engine.load_failed")}
      action={
        <Button size="sm" variant="outline" onClick={() => void retry()}>
          {msg("settings.retry")}
        </Button>
      }
    />
  );
}

function LanguageRow({ languages }: { languages: readonly string[] }) {
  const { dictationLanguage } = useDevicePrefs();
  return (
    <PrefSelect
      icon={Translate}
      label={msg("settings.chat.dictation_language")}
      value={languages.includes(dictationLanguage) ? dictationLanguage : AUTO}
      options={[
        { value: AUTO, label: msg("speech.language.auto"), icon: Translate },
        ...languages.map((code) => ({ value: code, label: languageName(code), icon: Translate })),
      ]}
      onChange={(next) => setDevicePrefs({ dictationLanguage: next === AUTO ? "" : next })}
    />
  );
}

function RouterModelRow() {
  const { dictationRouterModel } = useDevicePrefs();
  const { data, failed, reload } = useEngineRead(readRouterModels);
  if (failed && !data) return <LoadFailed retry={reload} />;
  return (
    <PrefSelect
      icon={Cloud}
      label={msg("speech.router_model")}
      description={
        dictationRouterModel ? undefined : msg("speech.router_model.missing")
      }
      value={data ? dictationRouterModel : null}
      options={(data ?? []).map(({ id, name }) => ({ value: id, label: name }))}
      onChange={(next) => setDevicePrefs({ dictationRouterModel: next })}
    />
  );
}

function CompanyRows({ company }: { company: SpeechCompany }) {
  const mayList = usePairedMay("POST /local/engine/v1/speech/openRouterModels");
  const { data, failed, reload } = useEngineRead(readKeys);
  return (
    <>
      {failed && !data ? (
        <LoadFailed retry={reload} />
      ) : (
        <CompanyKeyRow company={company} saved={data ? data[company] : null} reload={reload} />
      )}
      {company === "openrouter" && data?.openrouter && mayList && <RouterModelRow />}
      <LanguageRow languages={COMPANY_LANGUAGES} />
    </>
  );
}

function EngineRows() {
  const { dictationToEnglish } = useDevicePrefs();
  const [downloading, setDownloading] = React.useState(false);
  const read = React.useCallback(async () => {
    const engine = await readEngine();
    setDownloading(
      engine.kind === "ready" &&
        engine.models.some(({ state }) => state === "downloading" || state === "verifying"),
    );
    return engine;
  }, []);
  const { data, failed, reload } = useEngineRead(read, downloading ? POLL_MS : undefined);
  const { change } = useSpeechChange(reload);
  if (failed && !data) return <LoadFailed retry={reload} />;
  if (!data) return null;
  if (data.kind === "unsupported") {
    return (
      <p role="status" className={`${SETTINGS_DESCRIPTION_CLASS} py-2 ps-7`}>
        {msg("agent.composer.speech_unsupported")}
      </p>
    );
  }
  const active = data.models.find((model) => model.active);
  return (
    <>
      <SpeechModelList
        group="speech"
        source="huggingface.co"
        reload={reload}
        models={data.models.map((model) => ({
          id: model.id,
          name: model.name,
          detail: [
            formatMsg("speech.models.languages", { count: model.languages.length }),
            model.live && msg("speech.models.live"),
          ]
            .filter(Boolean)
            .join(" · "),
          recommended: model.recommended,
          active: model.active,
          download: model,
        }))}
      />
      {active && <LanguageRow languages={active.languages} />}
      {active?.translates && (
        <PrefSwitch
          icon={Translate}
          label={msg("speech.to_english")}
          description={msg("speech.to_english.description")}
          checked={dictationToEnglish}
          onChange={(next) => setDevicePrefs({ dictationToEnglish: next })}
        />
      )}
      <PairedFields call="POST /local/engine/v1/speech/setKeepLoaded">
        <PrefSelect
          icon={Cpu}
          label={msg("speech.acceleration")}
          description={msg("speech.acceleration.description")}
          value={data.acceleration}
          options={[
            { value: "auto", label: msg("speech.acceleration.auto") },
            { value: "cpu", label: msg("speech.acceleration.cpu") },
            ...data.devices.map(({ id, name }) => ({ value: `gpu:${id}`, label: name })),
          ]}
          onChange={(next) => void change(() => engineCall("speech", "setAcceleration", next))}
        />
        <PrefSelect<SpeechKeepLoaded>
          icon={Clock}
          label={msg("speech.keep_loaded")}
          description={msg("speech.keep_loaded.description")}
          value={data.keepLoaded}
          options={KEEP_LOADED.map((value) => ({ value, label: msg(`speech.keep_loaded.${value}`) }))}
          onChange={(next) => void change(() => engineCall("speech", "setKeepLoaded", next))}
        />
      </PairedFields>
    </>
  );
}

/** Who writes dictated words. Skynet's own model on this computer stays until the user picks another. */
export function DictationSourceSettings() {
  const { dictationSource: source } = useDevicePrefs();
  const mayKeys = usePairedMay("POST /local/engine/v1/speech/keys");
  const mayEngine = usePairedMay("POST /local/engine/v1/speech/engine");
  // Both answer only while the engine runs, so the answer also says if there is a choice.
  const { shown } = useEngineRead<unknown>(mayKeys ? readKeys : readEngine, undefined, mayKeys || mayEngine);
  if (!(mayKeys || mayEngine) || (!shown && source === "")) return null;
  return (
    <>
      <PrefSelect
        icon={Microphone}
        label={msg("speech.source")}
        description={sourceHint(source)}
        value={source || OWN}
        options={[
          { value: OWN, label: msg("speech.source.own"), icon: Cpu },
          // The saved source stays in the list without its permission, or the select would be empty.
          ...(mayEngine || source === "engine"
            ? [{ value: "engine", label: msg("speech.source.engine"), icon: Cpu }]
            : []),
          ...Object.entries(COMPANY_NAMES)
            .filter(([value]) => mayKeys || value === source)
            .map(([value, label]) => ({ value, label, icon: Cloud })),
        ]}
        onChange={(next) =>
          setDevicePrefs({ dictationSource: next === OWN ? "" : (next as DictationSource) })
        }
      />
      {source === "engine" && mayEngine && <EngineRows />}
      {source !== "" && source !== "engine" && mayKeys && <CompanyRows key={source} company={source} />}
    </>
  );
}
