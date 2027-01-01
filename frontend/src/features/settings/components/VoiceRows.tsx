"use client";

import * as React from "react";
import { toast } from "react-toastify";

import {
  cancelLocalDictationModel,
  downloadLocalDictationModel,
  getLocalDictation,
  removeLocalDictationModel,
  type LocalDictation,
} from "@/shared/lib/api";
import { readDevicePrefs, useDevicePrefs } from "@/shared/lib/device-prefs";
import { formatBytes, formatDuration } from "@/shared/lib/formatters";
import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";
import {
  chosenMicrophone,
  listMicrophones,
  microphoneOrder,
  saveMicrophoneOrder,
  SYSTEM_MICROPHONE,
} from "@/shared/lib/microphones";
import { getActiveLocale } from "@/shared/lib/runtime-locale";
import { DictationWave } from "@/shared/ui/agent/dictation-wave";
import { languageName, offlineLanguage } from "@/shared/ui/agent/local-dictation";
import { ArrowDown, ArrowUp, Microphone, Pause, Play, Translate, X } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { SETTINGS_DESCRIPTION_CLASS, SettingsRow } from "@/shared/ui/settings-row";

const TEST_SECONDS = 10;
const POLL_MS = 1000;

/** The order of the microphones and their test. A browser shows the names only after the user allows one. */
export function MicrophoneRows() {
  const prefs = useDevicePrefs();
  const [connected, setConnected] = React.useState<string[]>([]);
  const load = React.useCallback(() => {
    void listMicrophones().then((found) => {
      const labels = found.map((d) => d.label);
      setConnected(labels);
      // A microphone stays in the list after it is unplugged, so its place can be chosen then too.
      const saved = readDevicePrefs();
      const known = microphoneOrder(saved, []);
      if (labels.some((label) => !known.includes(label))) {
        saveMicrophoneOrder(microphoneOrder(saved, labels));
      }
    });
  }, []);
  React.useEffect(() => {
    load();
    const media = navigator.mediaDevices as MediaDevices | undefined;
    media?.addEventListener?.("devicechange", load);
    return () => media?.removeEventListener?.("devicechange", load);
  }, [load]);

  const order = microphoneOrder(prefs, connected);
  const isConnected = (label: string) => label === SYSTEM_MICROPHONE || connected.includes(label);
  const used = order.find(isConnected);
  const move = (from: number, to: number) => {
    const next = [...order];
    next.splice(to, 0, ...next.splice(from, 1));
    saveMicrophoneOrder(next);
  };
  return (
    <>
      <SettingsRow
        icon={Microphone}
        label={msg("settings.chat.microphones")}
        description={msg(
          order.length > 1
            ? "settings.chat.microphones.description"
            : "settings.chat.microphone.hidden",
        )}
      >
        {null}
      </SettingsRow>
      <ul aria-label={msg("settings.chat.microphones")} className="border-b border-border/40 pb-3 ps-7">
        {order.map((label, index) => {
          const name = label || msg("settings.chat.microphone.system");
          return (
            <li key={label} className="flex min-h-9 items-center gap-2 text-sm">
              <span className="w-4 shrink-0 text-muted-foreground tabular-nums">{index + 1}</span>
              <span dir="auto" className="min-w-0 truncate">
                {name}
              </span>
              <span className={`${SETTINGS_DESCRIPTION_CLASS} me-auto shrink-0`}>
                {label === used
                  ? msg("settings.chat.microphones.in_use")
                  : !isConnected(label) && msg("settings.chat.microphones.unplugged")}
              </span>
              {!isConnected(label) && (
                <Button
                  size="icon-sm"
                  variant="ghost"
                  aria-label={formatMsg("settings.chat.microphones.forget", { name })}
                  onClick={() => saveMicrophoneOrder(order.filter((entry) => entry !== label))}
                >
                  <X />
                </Button>
              )}
              {order.length > 1 && (
                <>
                  <Button
                    size="icon-sm"
                    variant="ghost"
                    disabled={index === 0}
                    aria-label={formatMsg("settings.chat.microphones.up", { name })}
                    onClick={() => move(index, index - 1)}
                  >
                    <ArrowUp />
                  </Button>
                  <Button
                    size="icon-sm"
                    variant="ghost"
                    disabled={index === order.length - 1}
                    aria-label={formatMsg("settings.chat.microphones.down", { name })}
                    onClick={() => move(index, index + 1)}
                  >
                    <ArrowDown />
                  </Button>
                </>
              )}
            </li>
          );
        })}
      </ul>
      <MicrophoneTest onAccess={load} />
    </>
  );
}

interface Take {
  stream?: MediaStream;
  recorder?: MediaRecorder;
  clock?: ReturnType<typeof setInterval>;
  unplugged?: boolean;
}

type TestPhase =
  | { kind: "idle" | "starting" }
  | { kind: "recording"; stream: MediaStream }
  | { kind: "ready"; url: string }
  | { kind: "failed"; error: MessageKey };

/** Record a few seconds and play them back. Nothing leaves the page, so silence points at the microphone. */
function MicrophoneTest({ onAccess }: { onAccess: () => void }) {
  const [phase, setPhase] = React.useState<TestPhase>({ kind: "idle" });
  const [elapsed, setElapsed] = React.useState(0);
  const take = React.useRef<Take | null>(null);
  const url = phase.kind === "ready" ? phase.url : null;

  const release = React.useCallback(() => {
    const current = take.current;
    take.current = null;
    clearInterval(current?.clock);
    if (current?.recorder?.state === "recording") current.recorder.stop();
    current?.stream?.getTracks().forEach((track) => track.stop());
  }, []);
  React.useEffect(() => release, [release]);
  React.useEffect(() => () => void (url && URL.revokeObjectURL(url)), [url]);

  const end = (next: TestPhase) => {
    release();
    setPhase(next);
  };
  const start = async () => {
    release();
    setElapsed(0);
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
      setPhase({ kind: "failed", error: "settings.chat.mic_test.unavailable" });
      return;
    }
    const current: Take = {};
    take.current = current;
    setPhase({ kind: "starting" });
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: await chosenMicrophone() });
      if (take.current !== current) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      current.stream = stream;
      onAccess();
      const recorder = new MediaRecorder(stream);
      current.recorder = recorder;
      const chunks: Blob[] = [];
      recorder.ondataavailable = ({ data }) => {
        if (data.size > 0) chunks.push(data);
      };
      recorder.onstop = () => {
        if (take.current !== current) return;
        if (chunks.length > 0) {
          const audio = new Blob(chunks, { type: recorder.mimeType });
          end({ kind: "ready", url: URL.createObjectURL(audio) });
        } else {
          end({
            kind: "failed",
            error: current.unplugged
              ? "settings.chat.mic_test.disconnected"
              : "settings.chat.mic_test.empty",
          });
        }
      };
      recorder.onerror = () => {
        if (take.current === current) end({ kind: "failed", error: "settings.chat.mic_test.failed" });
      };
      for (const track of stream.getTracks()) {
        track.onended = () => {
          current.unplugged = true;
          if (recorder.state === "recording") recorder.stop();
        };
      }
      const startedAt = Date.now();
      recorder.start();
      current.clock = setInterval(() => {
        const seconds = (Date.now() - startedAt) / 1000;
        setElapsed(Math.min(TEST_SECONDS, seconds));
        if (seconds >= TEST_SECONDS && recorder.state === "recording") recorder.stop();
      }, 100);
      setPhase({ kind: "recording", stream });
    } catch (err) {
      if (take.current !== current) return;
      const name = err instanceof Error || err instanceof DOMException ? err.name : "";
      end({
        kind: "failed",
        error:
          name === "NotAllowedError"
            ? "settings.chat.mic_test.refused"
            : name === "NotFoundError"
              ? "settings.chat.mic_test.none"
              : "settings.chat.mic_test.failed",
      });
    }
  };

  const busy = phase.kind === "starting" || phase.kind === "recording";
  return (
    <>
      <SettingsRow
        icon={Microphone}
        label={msg("settings.chat.mic_test")}
        description={msg("settings.chat.mic_test.description")}
      >
        {busy ? (
          <Button
            size="sm"
            variant="outline"
            disabled={phase.kind !== "recording"}
            onClick={() => take.current?.recorder?.stop()}
          >
            {msg("settings.chat.mic_test.stop")}
          </Button>
        ) : (
          <Button size="sm" variant="outline" onClick={() => void start()}>
            {msg(
              phase.kind === "ready"
                ? "settings.chat.mic_test.record_again"
                : "settings.chat.mic_test.record",
            )}
          </Button>
        )}
      </SettingsRow>
      {phase.kind !== "idle" && (
        <div className="flex min-h-10 items-center gap-3 border border-border/60 px-3 text-xs text-muted-foreground">
          {phase.kind === "failed" && (
            <p role="alert" className="min-w-0 flex-1 text-destructive">
              {msg(phase.error)}
            </p>
          )}
          {phase.kind === "starting" && (
            <span role="status" className="min-w-0 flex-1">
              {msg("settings.chat.mic_test.opening")}
            </span>
          )}
          {phase.kind === "recording" && (
            <>
              <DictationWave stream={phase.stream} className="flex-1" />
              <Clock now={elapsed} total={TEST_SECONDS} />
            </>
          )}
          {phase.kind === "ready" && (
            <Playback key={phase.url} url={phase.url} duration={elapsed} />
          )}
          <Button
            size="icon-sm"
            variant="ghost"
            aria-label={msg(
              phase.kind === "ready"
                ? "settings.chat.mic_test.discard"
                : "settings.chat.mic_test.cancel",
            )}
            onClick={() => end({ kind: "idle" })}
          >
            <X />
          </Button>
        </div>
      )}
    </>
  );
}

function Clock({ now, total }: { now: number; total: number }) {
  return (
    <span dir="ltr" className="shrink-0 tabular-nums">
      {formatDuration(now)} / {formatDuration(total)}
    </span>
  );
}

function Playback({ url, duration }: { url: string; duration: number }) {
  const player = React.useRef<HTMLAudioElement>(null);
  const [playing, setPlaying] = React.useState(false);
  const [position, setPosition] = React.useState(0);
  const [failed, setFailed] = React.useState(false);
  const toggle = () => {
    if (playing) {
      player.current?.pause();
      return;
    }
    setFailed(false);
    player.current?.play().catch(() => setFailed(true));
  };
  return (
    <>
      <audio
        ref={player}
        src={url}
        onPlay={() => setPlaying(true)}
        onPause={() => setPlaying(false)}
        onEnded={() => setPlaying(false)}
        onTimeUpdate={(event) => setPosition(event.currentTarget.currentTime)}
        onError={() => setFailed(true)}
      />
      <Button
        size="icon-sm"
        variant="ghost"
        aria-label={msg(playing ? "settings.chat.mic_test.pause" : "settings.chat.mic_test.play")}
        onClick={toggle}
      >
        {playing ? <Pause /> : <Play />}
      </Button>
      {failed ? (
        <p role="alert" className="min-w-0 flex-1 text-destructive">
          {msg("settings.chat.mic_test.play_failed")}
        </p>
      ) : (
        <span className="flex-1">
          <Clock now={Math.min(position, duration)} total={duration} />
        </span>
      )}
    </>
  );
}

/** The offline model of the dictation language: download, cancel and remove. */
export function DictationModelRow({ choice }: { choice: string }) {
  const language = choice || offlineLanguage(getActiveLocale());
  const [read, setRead] = React.useState<{ language: string; state: LocalDictation } | null>(null);
  const [busy, setBusy] = React.useState(false);
  const shown = React.useRef(language);
  const refresh = React.useCallback(async () => {
    const state = await getLocalDictation(language).catch(() => null);
    // The user can choose another language before this answer arrives.
    if (state && shown.current === language) setRead({ language, state });
  }, [language]);
  React.useEffect(() => {
    shown.current = language;
    void refresh();
    return () => void (shown.current = "");
  }, [language, refresh]);

  const state = read?.language === language ? read.state : null;
  const downloading = state?.model === "downloading";
  React.useEffect(() => {
    if (!downloading) return;
    const timer = setInterval(() => void refresh(), POLL_MS);
    return () => clearInterval(timer);
  }, [downloading, refresh]);

  if (!state?.available || state.model === "unsupported") return null;
  const act = async (call: (language: string) => Promise<void>) => {
    setBusy(true);
    try {
      await call(language);
    } catch {
      toast.error(msg("settings.chat.dictation_model.failed"));
    }
    await refresh();
    setBusy(false);
  };
  const name = languageName(language);
  return (
    <SettingsRow
      icon={Translate}
      label={msg("settings.chat.dictation_model")}
      description={
        downloading
          ? formatMsg("settings.chat.dictation_model.downloading", {
              language: name,
              done: formatBytes(state.done),
              total: formatBytes(state.total),
            })
          : formatMsg(
              state.model === "ready"
                ? "settings.chat.dictation_model.ready"
                : "settings.chat.dictation_model.missing",
              { language: name },
            )
      }
    >
      <Button
        size="sm"
        variant="outline"
        disabled={busy}
        onClick={() =>
          void act(
            downloading
              ? cancelLocalDictationModel
              : state.model === "ready"
                ? removeLocalDictationModel
                : downloadLocalDictationModel,
          )
        }
      >
        {msg(
          downloading
            ? "settings.chat.dictation_model.cancel"
            : state.model === "ready"
              ? "settings.chat.dictation_model.remove"
              : "settings.chat.dictation_model.download",
        )}
      </Button>
    </SettingsRow>
  );
}
