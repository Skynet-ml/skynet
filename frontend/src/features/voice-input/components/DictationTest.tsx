"use client";

import * as React from "react";

import { useDevicePrefs } from "@/shared/lib/device-prefs";
import { msg } from "@/shared/lib/messages";
import { getActiveLocale } from "@/shared/lib/runtime-locale";
import { DictationWave } from "@/shared/ui/agent/dictation-wave";
import { useDictation } from "@/shared/ui/agent/use-dictation";
import { Microphone, X } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { SettingsRow } from "@/shared/ui/settings-row";
import { WaitProgress } from "@/shared/ui/wait-progress";

import { sourceHint } from "../lib";

/** One take with the source of the settings. Its words stay on this page, and no text model corrects them. */
export function DictationTest() {
  const { dictationSource } = useDevicePrefs();
  const [words, setWords] = React.useState("");
  const [note, setNote] = React.useState("");
  const heard = React.useRef(false);
  const dictation = useDictation({
    cleanUp: false,
    language: getActiveLocale(),
    onText: (text, incomplete) => {
      heard.current = true;
      setWords(text);
      if (incomplete) setNote(msg("speech.test.cut_off"));
    },
    // With words, the notice speaks of the message box, and a test has none.
    onNotice: (notice) => {
      if (!heard.current) setNote(notice);
    },
  });
  const { state, starting, downloading, wait } = dictation;
  if (!dictation.available) return null;
  const recording = state.kind === "rec";
  const active = starting || recording || state.kind === "busy";
  const shown = active ? dictation.live.final + dictation.live.partial : words;
  return (
    <>
      <SettingsRow
        icon={Microphone}
        label={msg("speech.test")}
        description={`${msg("speech.test.description")} ${sourceHint(dictationSource)}`}
      >
        <Button
          size="sm"
          variant="outline"
          disabled={active && !recording}
          onClick={() => {
            if (recording) return dictation.finish();
            heard.current = false;
            setWords("");
            setNote("");
            void dictation.start();
          }}
        >
          {msg(recording ? "speech.test.stop" : "speech.test.start")}
        </Button>
        {active && (
          <Button
            size="icon-sm"
            variant="ghost"
            aria-label={msg("speech.test.cancel")}
            onClick={dictation.discard}
          >
            <X />
          </Button>
        )}
      </SettingsRow>
      {recording && <DictationWave stream={dictation.stream} className="h-10 w-full" />}
      {downloading ? (
        <WaitProgress wait={downloading} label={msg("agent.composer.offline_downloading")} />
      ) : (
        wait && <WaitProgress wait={wait} label={msg("agent.composer.transcribing")} />
      )}
      {shown && (
        <p dir="auto" role="status" className="py-2 ps-7 text-sm break-words whitespace-pre-wrap">
          {shown}
        </p>
      )}
      {state.kind === "err" ? (
        <p role="alert" className="py-2 ps-7 text-xs text-destructive">
          {state.message}
        </p>
      ) : (
        note && (
          <p role="status" className="py-2 ps-7 text-xs text-muted-foreground">
            {note}
          </p>
        )
      )}
    </>
  );
}
