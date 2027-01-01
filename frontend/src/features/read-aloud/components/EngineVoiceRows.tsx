"use client";

import * as React from "react";

import { EngineError, engineCall, useEngineRead } from "@/features/local-engine";
import type {
  SpeechCompany,
  SpeechDownload,
  VoiceCatalog,
  VoiceSource,
} from "@/features/local-engine/types";
import { CompanyKeyRow, modelFailure, SpeechModelList } from "@/features/voice-input";
import { formatMsg, msg } from "@/shared/lib/messages";
import { Cpu } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { PrefSelect } from "@/shared/ui/pref-rows";
import { Button } from "@/shared/ui/primitives/button";
import { SETTINGS_DESCRIPTION_CLASS } from "@/shared/ui/settings-row";

import { chosenVoice, readyModels, type EngineVoice } from "../engine-voices";
import { VoiceRow } from "./VoiceRow";

const POLL_MS = 1000;
const WORD_TIMING = "word-timing";
const working = (download: SpeechDownload | null) =>
  download?.state === "downloading" || download?.state === "verifying";

interface Props {
  source: VoiceSource;
  pick: EngineVoice | undefined;
  sampling: boolean;
  onSample: (play: boolean) => void;
  onPick: (pick: EngineVoice) => void;
}

function LoadFailed({ message, retry }: { message: string; retry: () => Promise<void> }) {
  return (
    <InlineErrorRow
      className="my-2"
      message={message}
      action={
        <Button size="sm" variant="outline" onClick={() => void retry()}>
          {msg("settings.retry")}
        </Button>
      }
    />
  );
}

/** The model and the voice of a list that is here. */
function Choice({ catalog, pick, sampling, onSample, onPick }: { catalog: VoiceCatalog } & Omit<Props, "source">) {
  const models = readyModels(catalog);
  const chosen = chosenVoice(catalog, pick);
  if (!chosen) return null;
  const { model, voice } = chosen;
  return (
    <>
      {catalog.choosesModel && models.length > 1 && (
        <PrefSelect
          icon={Cpu}
          label={msg("read_aloud.model")}
          value={model.id}
          options={models.map(({ id, name }) => ({ value: id, label: name }))}
          onChange={(id) => onPick({ model: id, voice: null })}
        />
      )}
      <VoiceRow
        voices={model.voices}
        value={voice}
        sampling={sampling}
        onSample={onSample}
        onPick={(id) => onPick({ model: model.id, voice: id })}
      />
    </>
  );
}

/** Marks each word at its real time. Off until the user downloads its model. */
function WordTiming({ download, reload }: { download: SpeechDownload; reload: () => Promise<void> }) {
  return (
    <div className="pt-3">
      <p className="ps-7 text-sm font-medium">{msg("read_aloud.word_timing")}</p>
      <p className={`${SETTINGS_DESCRIPTION_CLASS} pb-2 ps-7`}>
        {msg("read_aloud.word_timing.description")}
      </p>
      <SpeechModelList
        group="readAloud"
        source="huggingface.co"
        canLink={false}
        reload={reload}
        models={[{ id: WORD_TIMING, name: msg("read_aloud.word_timing.model"), download }]}
      />
    </div>
  );
}

/** The voices of one source, and its models on this computer. */
function SourceVoices({ source, ...props }: Props) {
  const [downloading, setDownloading] = React.useState(false);
  const [reason, setReason] = React.useState("");
  const read = React.useCallback(async () => {
    try {
      const catalog = await engineCall<VoiceCatalog>("readAloud", "voices", source);
      if (catalog.failed && catalog.models.length === 0) throw new Error("The source gave no list");
      setDownloading(
        working(catalog.wordTiming) || catalog.models.some(({ download }) => working(download)),
      );
      return catalog;
    } catch (error) {
      setReason(error instanceof EngineError ? modelFailure(error) : msg("settings.engine.load_failed"));
      throw error;
    }
  }, [source]);
  const { data, failed, reload } = useEngineRead(read, downloading ? POLL_MS : undefined);
  if (failed && !data) return <LoadFailed message={reason} retry={reload} />;
  if (!data) return null;
  // The engine lists its models also when this computer or this app cannot run them.
  if (source === "engine" && data.failed) {
    return (
      <p role="status" className={`${SETTINGS_DESCRIPTION_CLASS} py-2 ps-7`}>
        {msg("read_aloud.engine_unsupported")}
      </p>
    );
  }
  return (
    <>
      <Choice catalog={data} {...props} />
      {source === "engine" && (
        <SpeechModelList
          group="readAloud"
          source="huggingface.co, github.com"
          reload={reload}
          models={data.models.flatMap(({ id, name, languages, recommended, download }) => {
            const detail = languages.length
              ? formatMsg("speech.models.languages", { count: languages.length })
              : undefined;
            return download ? [{ id, name, detail, recommended, download }] : [];
          })}
        />
      )}
      {data.wordTiming && <WordTiming download={data.wordTiming} reload={reload} />}
    </>
  );
}

const readKeys = () => engineCall<Record<SpeechCompany, boolean>>("speech", "keys");

function CompanyRows({ source, ...props }: Props & { source: Exclude<VoiceSource, "engine"> }) {
  const { data, failed, reload } = useEngineRead(readKeys);
  if (failed && !data) return <LoadFailed message={msg("settings.engine.load_failed")} retry={reload} />;
  return (
    <>
      <CompanyKeyRow company={source} saved={data ? data[source] : null} reload={reload} />
      {data?.[source] && <SourceVoices source={source} {...props} />}
    </>
  );
}

/** The rows of a source that is not the operating system. */
export function EngineVoiceRows({ source, ...props }: Props) {
  return source === "engine" ? (
    <SourceVoices source={source} {...props} />
  ) : (
    <CompanyRows source={source} {...props} />
  );
}
