"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, useEngineRead } from "@/features/local-engine";
import type { ModelChoice } from "@/features/local-engine/types";
import { TextModelMenu, useTextModels } from "@/features/text-generation";
import { setDevicePrefs, useDevicePrefs } from "@/shared/lib/device-prefs";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { PencilSimple, Sparkle, TextT } from "@/shared/ui/icons";
import { PrefSwitch } from "@/shared/ui/pref-rows";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { SettingsRow } from "@/shared/ui/settings-row";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";

import { modelFailure } from "../lib";

const readModel = () => engineCall<{ model: ModelChoice | null }>("speech", "cleanUpModel");

function CleanUpDetails() {
  const prefs = useDevicePrefs();
  const { data, reload } = useEngineRead(readModel);
  const source = useTextModels();
  // The menu can change two times before the first answer, so the changes go out in their order.
  const last = React.useRef<Promise<unknown>>(Promise.resolve());
  const save = (model?: ModelChoice) => {
    last.current = last.current
      .then(() => engineCall("speech", "setCleanUpModel", ...(model ? [model] : [])))
      .catch((error: unknown) => toast.error(modelFailure(error)))
      .then(() => reload());
  };
  return (
    <>
      <SettingsRow
        icon={Sparkle}
        label={msg("speech.clean_up.model")}
        description={data && !data.model ? msg("speech.clean_up.model_default") : undefined}
      >
        <TextModelMenu source={source} choice={data?.model ?? null} follows={null} onChange={save} />
        {data?.model && (
          <Button size="sm" variant="ghost" onClick={() => save()}>
            {msg("speech.clean_up.model_reset")}
          </Button>
        )}
      </SettingsRow>
      <SettingsRow
        icon={TextT}
        label={msg("speech.correction_word")}
        description={msg("speech.correction_word.description")}
      >
        <Input
          className={cn(TOUCH_FIELD_SM, "w-full sm:w-44")}
          dir="auto"
          maxLength={50}
          aria-label={msg("speech.correction_word")}
          placeholder={msg("speech.correction_word.example")}
          defaultValue={prefs.dictationCorrectionWord}
          onBlur={(event) =>
            setDevicePrefs({ dictationCorrectionWord: event.currentTarget.value.trim() })
          }
        />
      </SettingsRow>
      <SettingsRow
        icon={PencilSimple}
        label={msg("speech.instructions")}
        description={msg("speech.instructions.description")}
        wide
      >
        <Textarea
          dir="auto"
          rows={3}
          maxLength={500}
          aria-label={msg("speech.instructions")}
          defaultValue={prefs.dictationCleanUpInstructions}
          onBlur={(event) =>
            setDevicePrefs({ dictationCleanUpInstructions: event.currentTarget.value.trim() })
          }
        />
      </SettingsRow>
    </>
  );
}

/** A text model corrects the dictated words. Off until the user turns it on. */
export function CleanUpSettings() {
  const { dictationCleanUp } = useDevicePrefs();
  const { shown } = useEngineRead(readModel);
  if (!shown && !dictationCleanUp) return null;
  return (
    <>
      <PrefSwitch
        icon={Sparkle}
        label={msg("speech.clean_up")}
        description={msg("speech.clean_up.description")}
        checked={dictationCleanUp}
        onChange={(next) => setDevicePrefs({ dictationCleanUp: next })}
      />
      {dictationCleanUp && <CleanUpDetails />}
    </>
  );
}
