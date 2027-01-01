"use client";

import * as React from "react";

import { EngineError } from "@/features/local-engine";
import { usePairedBrowser } from "@/shared/hooks/use-paired-browser";
import { useWait } from "@/shared/hooks/use-wait";
import {
  ApiError,
  getLocalDictation,
  startLiveTranscription,
  startLocalDictation,
  transcribeAudio,
} from "@/shared/lib/api";
import { readDevicePrefs, useDevicePrefs } from "@/shared/lib/device-prefs";
import { chosenMicrophone } from "@/shared/lib/microphones";
import { msg } from "@/shared/lib/messages";
import { isLocalMode, isPairedBrowser } from "@/shared/lib/runtime-env";

import {
  canStreamLive,
  languageHints,
  openLiveTranscription,
  type LiveText,
  type LiveTranscription,
} from "./live-transcription";
import { cleanDictation } from "./dictation-cleanup";
import {
  cleanUpWords,
  openEngineStream,
  prepareEngineDictation,
  speechFailure,
  transcribeWithEngine,
  type EngineSource,
} from "./engine-dictation";
import { offlineLanguage, prepareOfflineDictation, type ModelProgress } from "./local-dictation";

/** The composer's voice state: recording live, transcribing the take, or
 *  showing a short-lived failure before returning to idle. */
export type DictationState =
  | { kind: "idle" }
  | { kind: "rec" }
  | { kind: "busy" }
  | { kind: "err"; message: string };

const ERR_DISMISS_MS = 4500;
// A reason that "try again" won't fix needs long enough to be read.
const REASON_DISMISS_MS = 6000;
const MAX_TAKE_MS = 10 * 60_000;
const SILENCE_MS = 60_000;
// Three failures this close together are not chance, so the mic rests as long again.
const FAILURE_LIMIT = 3;
const FAILURE_WINDOW_MS = 10_000;
// The engine's own model works through the rest of a take after the user stops.
const ENGINE_FINISH_MS = 60_000;
const NO_WORDS: LiveText = { final: "", partial: "" };
// Kept for the page's life, so a new composer shows no microphone that it must hide again.
let offlineMissing = false;

/** The backend's own reason when retrying can't help (no key, not eligible,
 *  over a cap, too large); null for a transient failure. */
function blockedReason(err: unknown): string | null {
  if (!(err instanceof ApiError)) return null;
  if (!err.code?.startsWith("transcription.")) return null;
  return err.code === "transcription.failed" ? null : err.message;
}

/**
 * What writes the words in place of Skynet's own model. That model runs in the window of
 * the computer, so a paired browser uses the computer's chat engine, as T3's web app does.
 */
function wordSource(): EngineSource | null {
  return readDevicePrefs().dictationSource || (isPairedBrowser() ? "engine" : null);
}

/** Why a take with words ended before its last ones came. */
function cutOff(): string {
  return msg(
    isLocalMode() ? "agent.composer.offline_stopped" : "agent.composer.stopped_connection",
  );
}

/**
 * Record → transcribe → hand the text back for the draft. The transcript
 * only lands in the caller's input — it never fires a send on its own.
 * The words stream in while the user talks. Each take is also recorded, so
 * where the stream does not start the clip goes to ``POST /transcribe``
 * instead. Safari records AAC-in-MP4, everywhere else webm/opus.
 *
 * In the desktop app's local mode the app's own backend makes the text, or the source that the
 * user chose in the settings, and only that: where it fails the take fails, and the audio goes
 * nowhere else.
 *
 * With ``onRecording`` a take makes no text at all: the caller gets the recording.
 * With ``cleanUp`` off no text model corrects the words, whatever the settings say.
 */
export function useDictation({
  onText,
  onNotice,
  onEnd,
  onRecording,
  draft,
  outlives = false,
  cleanUp = true,
  language,
}: {
  /** Receives the finished transcript (trimmed, non-empty). `incomplete` is true
   *  when the connection dropped, so the last words can be missing. */
  onText: (text: string, incomplete: boolean) => void;
  /** Says why a take that has words stopped without the user. */
  onNotice?: (message: string) => void;
  /** A take ended, with words or without. */
  onEnd?: () => void;
  /** Receives the recording itself in place of its words, for a model that takes audio. */
  onRecording?: (file: File) => void;
  /** The text that the words come after. The model that corrects the words reads it. */
  draft?: () => string;
  /** Hand over the words of a finished take also after an unmount: `onText` reaches a draft
   *  that the host does not own. */
  outlives?: boolean;
  /** Let the text model of the settings correct the words. */
  cleanUp?: boolean;
  /** BCP-47 UI locale forwarded as a soft STT hint. */
  language?: string;
}) {
  const [state, setState] = React.useState<DictationState>({ kind: "idle" });
  const [live, setLive] = React.useState<LiveText>(NO_WORDS);
  // The live mic stream, so the composer can draw its level while recording.
  const [stream, setStream] = React.useState<MediaStream | null>(null);
  // True while the browser asks for the mic, so a second click cannot start a second take.
  const [starting, setStarting] = React.useState(false);
  const startingRef = React.useRef(false);
  // The take that is being transcribed. It stays after the end, so its duration teaches the next one.
  const [taken, setTaken] = React.useState({ live: false, seconds: 0 });
  const wait = useWait({
    // The live stream already has the words, so only its last ones are still to come.
    key: taken.live ? "dictation-live" : "dictation",
    active: state.kind === "busy",
    failed: state.kind === "err",
    size: taken.live ? undefined : taken.seconds,
  });
  // The first take of a language in local mode waits for its model.
  const [download, setDownload] = React.useState<ModelProgress | null>(null);
  const downloading = useWait({
    key: "dictation-model",
    active: download !== null,
    failed: state.kind === "err",
    measured: download ?? undefined,
  });
  const [available, setAvailable] = React.useState(!offlineMissing);
  React.useEffect(() => {
    if (!isLocalMode() || isPairedBrowser()) return;
    getLocalDictation().then(
      (found) => {
        offlineMissing = !found.available;
        setAvailable(found.available);
      },
      // A click asks again and shows the reason.
      () => undefined,
    );
  }, []);
  const startedAtRef = React.useRef(0);
  // Teardown moves this on, so a take whose mic prompt resolves late knows it is stale.
  const takeRef = React.useRef(0);
  const finalRef = React.useRef<AbortController | null>(null);
  const recorderRef = React.useRef<MediaRecorder | null>(null);
  const streamRef = React.useRef<MediaStream | null>(null);
  const chunksRef = React.useRef<Blob[]>([]);
  const mimeRef = React.useRef("audio/webm;codecs=opus");
  const tickRef = React.useRef<number | undefined>(undefined);
  const dismissRef = React.useRef<number | undefined>(undefined);
  // start() is declared first, so its stop handler reaches these through refs.
  const settleRef = React.useRef<() => void>(() => {});
  const endTakeRef = React.useRef<(take: number, notice?: string) => void>(() => {});
  const stopTakeRef = React.useRef<(notice?: string) => void>(() => {});
  const liveRef = React.useRef<LiveTranscription | null>(null);
  const wordsRef = React.useRef<LiveText>(NO_WORDS);
  const heardAtRef = React.useRef(0);
  const failuresRef = React.useRef<number[]>([]);
  const onTextRef = React.useRef(onText);
  const onNoticeRef = React.useRef(onNotice);
  const onEndRef = React.useRef(onEnd);
  const onRecordingRef = React.useRef(onRecording);
  // The running take gives its recording. A model change in the take does not change that.
  const rawRef = React.useRef(false);
  // The running take gets its words here, also when the user changes the setting in the take.
  const sourceRef = React.useRef<EngineSource | null>(null);
  const draftRef = React.useRef(draft);
  const paired = usePairedBrowser();
  const otherSource = useDevicePrefs().dictationSource !== "";
  const outlivesRef = React.useRef(outlives);
  // The user finished the take and its words are on their way.
  const settledRef = React.useRef(false);
  React.useEffect(() => {
    onTextRef.current = onText;
    onNoticeRef.current = onNotice;
    onEndRef.current = onEnd;
    onRecordingRef.current = onRecording;
    draftRef.current = draft;
    outlivesRef.current = outlives;
  }, [onText, onNotice, onEnd, onRecording, draft, outlives]);

  const teardown = React.useCallback(() => {
    takeRef.current += 1;
    settledRef.current = false;
    window.clearInterval(tickRef.current);
    // The user left this take, so drop its reply. The server still runs and pays for it.
    finalRef.current?.abort();
    finalRef.current = null;
    liveRef.current?.close();
    liveRef.current = null;
    wordsRef.current = NO_WORDS;
    setLive(NO_WORDS);
    setDownload(null);
    const recorder = recorderRef.current;
    if (recorder && recorder.state !== "inactive") {
      recorder.ondataavailable = null;
      recorder.onstop = null;
      recorder.stop();
    }
    recorderRef.current = null;
    streamRef.current?.getTracks().forEach((track) => track.stop());
    streamRef.current = null;
    setStream(null);
    onEndRef.current?.();
  }, []);

  const show = React.useCallback(
    (message: string, dismissMs = ERR_DISMISS_MS) => {
      teardown();
      setState({ kind: "err", message });
      // A new failure restarts the timer, so an old one cannot cut its message short.
      window.clearTimeout(dismissRef.current);
      dismissRef.current = window.setTimeout(
        () => setState((s) => (s.kind === "err" ? { kind: "idle" } : s)),
        dismissMs,
      );
    },
    [teardown],
  );

  const fail = React.useCallback(
    (message: string, dismissMs?: number) => {
      failuresRef.current = [...failuresRef.current, Date.now()].slice(-FAILURE_LIMIT);
      show(message, dismissMs);
    },
    [show],
  );

  const releaseMic = React.useCallback(() => {
    streamRef.current?.getTracks().forEach((track) => track.stop());
    streamRef.current = null;
    setStream(null);
    recorderRef.current = null;
  }, []);

  // Hand over a take's words. A take that ended by itself also says why.
  const deliver = React.useCallback(
    (text: string, notice?: string, incomplete = false) => {
      const prefs = readDevicePrefs();
      const clean = isLocalMode()
        ? cleanDictation(text, offlineLanguage(language), prefs.removeHesitation, prefs.removeRepeats)
        : text;
      const hand = (words: string, reason?: string) => {
        teardown();
        setState({ kind: "idle" });
        // A take of only "um" has no words.
        if (words) onTextRef.current(words, incomplete);
        if (reason) onNoticeRef.current?.(reason);
      };
      if (!isLocalMode() || !cleanUp || !prefs.dictationCleanUp || !clean || incomplete) {
        hand(clean, notice);
        return;
      }
      const take = takeRef.current;
      releaseMic();
      cleanUpWords(clean, draftRef.current?.() ?? "").then(
        (words) => {
          if (take === takeRef.current) hand(words || clean, notice);
        },
        () => {
          if (take === takeRef.current) hand(clean, notice ?? msg("agent.composer.clean_up_failed"));
        },
      );
    },
    [cleanUp, language, releaseMic, teardown],
  );

  const start = React.useCallback(async () => {
    if (recorderRef.current || startingRef.current) return;
    const [first, , last] = failuresRef.current;
    if (
      first !== undefined &&
      last !== undefined &&
      last - first < FAILURE_WINDOW_MS &&
      Date.now() - last < FAILURE_WINDOW_MS
    ) {
      show(msg("agent.composer.dictation_paused"), REASON_DISMISS_MS);
      return;
    }
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
      fail(msg("agent.composer.mic_unavailable"));
      return;
    }
    const take = takeRef.current;
    startingRef.current = true;
    setStarting(true);
    const raw = Boolean(onRecordingRef.current);
    rawRef.current = raw;
    const source = isLocalMode() && !raw ? wordSource() : null;
    sourceRef.current = source;
    const offline = isLocalMode() && !raw && !source ? offlineLanguage(language) : null;
    let engineLive = false;
    let stream: MediaStream;
    try {
      if (source) {
        const ready = await prepareEngineDictation(source);
        if (take !== takeRef.current) return;
        if ("error" in ready) {
          fail(ready.error, REASON_DISMISS_MS);
          return;
        }
        engineLive = ready.live;
      }
      if (offline) {
        const ready = canStreamLive()
          ? await prepareOfflineDictation(
              offline,
              setDownload,
              () => take !== takeRef.current,
            )
          : { error: msg("agent.composer.offline_unavailable") };
        setDownload(null);
        if (ready === "stopped" || take !== takeRef.current) return;
        if (typeof ready === "object") {
          fail(ready.error, REASON_DISMISS_MS);
          return;
        }
        // The user can be busy with something else by now, so the mic does not open by itself.
        if (ready === "downloaded") {
          onNoticeRef.current?.(msg("agent.composer.offline_ready"));
          return;
        }
      }
      stream = await navigator.mediaDevices.getUserMedia({ audio: await chosenMicrophone() });
    } catch {
      if (take === takeRef.current) fail(msg("agent.composer.mic_unavailable"));
      return;
    } finally {
      startingRef.current = false;
      setStarting(false);
    }
    // An unmount during the mic prompt already ran teardown; this take has no owner.
    if (take !== takeRef.current) {
      stream.getTracks().forEach((track) => track.stop());
      return;
    }
    // Safari records AAC-in-MP4, everywhere else webm/opus.
    const isSafari = /apple/i.test(navigator.vendor);
    // A CLI that takes audio reads MP4 more often than webm.
    const candidates = isSafari || raw
      ? ["audio/mp4", "audio/webm;codecs=opus"]
      : ["audio/webm;codecs=opus", "audio/mp4"];
    const mime =
      candidates.find((c) => MediaRecorder.isTypeSupported(c)) ?? "audio/webm;codecs=opus";
    mimeRef.current = mime;
    // Own the stream first, so a failure below lets teardown release the mic.
    streamRef.current = stream;
    setStream(stream);
    let recorder: MediaRecorder;
    try {
      recorder = new MediaRecorder(stream, { mimeType: mime });
    } catch {
      try {
        recorder = new MediaRecorder(stream);
      } catch {
        fail(msg("agent.composer.mic_unavailable"));
        return;
      }
    }
    recorderRef.current = recorder;
    chunksRef.current = [];
    recorder.ondataavailable = (ev) => {
      if (ev.data && ev.data.size > 0) chunksRef.current.push(ev.data);
    };
    const t0 = Date.now();
    // The browser stops the recorder by itself when the mic goes away (unplugged,
    // permission revoked). Send what was recorded, as Finish does; stopTake()
    // replaces this handler for a stop the user or a limit asks for.
    recorder.onstop = () => {
      if (recorderRef.current !== recorder) return;
      const take = takeRef.current;
      settleRef.current();
      endTakeRef.current(take, msg("agent.composer.stopped_mic"));
    };
    startedAtRef.current = t0;
    heardAtRef.current = t0;
    tickRef.current = window.setInterval(() => {
      const now = Date.now();
      if (now - t0 >= MAX_TAKE_MS) stopTakeRef.current(msg("agent.composer.stopped_limit"));
      // Without the live stream nothing says whether the user still talks.
      else if (liveRef.current && now - heardAtRef.current >= SILENCE_MS)
        stopTakeRef.current(msg("agent.composer.stopped_silence"));
    }, 500);
    setState({ kind: "rec" });
    try {
      recorder.start(1000);
      // The browser may record another type than the one asked for, or pick
      // one itself when the recorder had no type; the file name follows it.
      mimeRef.current = recorder.mimeType || mime;
    } catch {
      fail(msg("agent.composer.mic_unavailable"));
      return;
    }
    if (raw || !canStreamLive() || (source && !engineLive)) return;
    liveRef.current = openLiveTranscription({
      stream,
      requestSession: source
        ? openEngineStream
        : offline
          ? (signal) => startLocalDictation(offline, readDevicePrefs().skipSilence, signal)
          : startLiveTranscription,
      ...(source && { finishTimeoutMs: ENGINE_FINISH_MS }),
      hints: languageHints([...(language ? [language] : []), ...navigator.languages]),
      onText: (words) => {
        if (take !== takeRef.current) return;
        const before = wordsRef.current;
        if (words.final + words.partial !== before.final + before.partial) {
          heardAtRef.current = Date.now();
        }
        wordsRef.current = words;
        setLive(words);
      },
      onLost: () => {
        if (take !== takeRef.current) return;
        liveRef.current = null;
        const { final, partial } = wordsRef.current;
        const words = (final + partial).trim();
        // Before the first word the recording takes over, and the user keeps talking.
        if (!words) {
          if (offline) fail(msg("agent.composer.offline_failed"));
          return;
        }
        failuresRef.current = [...failuresRef.current, Date.now()].slice(-FAILURE_LIMIT);
        deliver(words, cutOff(), true);
      },
    });
  }, [deliver, fail, language, show]);

  // Send the stopped take for the final transcript. The take is read before the
  // stop event, so an unmount or a failure in that gap drops the clip unsent.
  const sendTake = React.useCallback(
    (take: number, notice?: string) => {
      if (rawRef.current) {
        const mp4 = mimeRef.current.startsWith("audio/mp4");
        const file = new File(chunksRef.current, mp4 ? "recording.m4a" : "recording.webm", {
          type: mp4 ? "audio/mp4" : "audio/webm",
        });
        chunksRef.current = [];
        if (!file.size) {
          fail(msg("agent.composer.recording_empty"));
          return;
        }
        teardown();
        setState({ kind: "idle" });
        onRecordingRef.current?.(file);
        if (notice) onNoticeRef.current?.(msg("agent.composer.recording_stopped"));
        return;
      }
      const source = sourceRef.current;
      // Offline audio never leaves this computer.
      if (isLocalMode() && !source) {
        fail(msg("agent.composer.offline_failed"));
        return;
      }
      const blob = new Blob(chunksRef.current, { type: mimeRef.current });
      chunksRef.current = [];
      releaseMic();
      const ctrl = new AbortController();
      finalRef.current = ctrl;
      void (async () => {
        try {
          const filename = mimeRef.current.startsWith("audio/mp4") ? "take.m4a" : "take.webm";
          const { text } = source
            ? { text: await transcribeWithEngine(source, blob) }
            : await transcribeAudio(blob, filename, language, { signal: ctrl.signal });
          if (take !== takeRef.current) return;
          const clean = (text ?? "").trim();
          // Silence or a decode miss isn't a draft — surface it as a
          // retryable failure instead of appending nothing.
          if (!clean) throw new Error("empty transcript");
          deliver(clean, notice);
        } catch (err) {
          if (take !== takeRef.current) return;
          const reason =
            source && err instanceof EngineError ? speechFailure(err) : blockedReason(err);
          if (reason) fail(reason, REASON_DISMISS_MS);
          else fail(msg("agent.composer.transcribe_failed"));
        } finally {
          if (finalRef.current === ctrl) finalRef.current = null;
        }
      })();
    },
    [deliver, fail, language, releaseMic, teardown],
  );

  // The stream already has the words, so the recording is only sent where it failed.
  const endTake = React.useCallback(
    (take: number, notice?: string) => {
      if (take !== takeRef.current) return;
      const stream = liveRef.current;
      // Without a full live transcript the wait is not a live one, so it must not teach that time.
      const streamFailed = () => setTaken((t) => (t.live ? { ...t, live: false } : t));
      if (!stream) {
        streamFailed();
        sendTake(take, notice);
        return;
      }
      void stream.finish().then((text) => {
        if (take !== takeRef.current) return;
        liveRef.current = null;
        if (text === null) streamFailed();
        const { final, partial } = wordsRef.current;
        const words = (text ?? final + partial).trim();
        if (words && text === null) deliver(words, cutOff(), true);
        else if (words) deliver(words, notice);
        else if (text === null) sendTake(take, notice);
        else {
          teardown();
          setState({ kind: "idle" });
        }
      });
    },
    [deliver, sendTake, teardown],
  );

  // Stop the timer and show the take as busy until its transcript returns.
  const settle = React.useCallback(() => {
    settledRef.current = true;
    window.clearInterval(tickRef.current);
    // The waveform freezes on the take as soon as the user stops talking.
    setStream(null);
    setTaken({
      live: liveRef.current !== null,
      seconds: (Date.now() - startedAtRef.current) / 1000,
    });
    setState({ kind: "busy" });
  }, []);

  const stopTake = React.useCallback(
    (notice?: string) => {
      const recorder = recorderRef.current;
      if (!recorder || recorder.state === "inactive") return;
      const take = takeRef.current;
      recorder.onstop = () => endTake(take, notice);
      settle();
      recorder.stop();
    },
    [endTake, settle],
  );
  React.useEffect(() => {
    settleRef.current = settle;
    endTakeRef.current = endTake;
    stopTakeRef.current = stopTake;
  }, [settle, endTake, stopTake]);

  const finish = React.useCallback(() => stopTake(), [stopTake]);

  /** Drop the take and its words; a mic prompt that is still open starts no take. */
  const discard = React.useCallback(() => {
    teardown();
    setState({ kind: "idle" });
  }, [teardown]);

  // A recording left running when the host unmounts would hold the mic open.
  React.useEffect(
    () => () => {
      if (!(outlivesRef.current && settledRef.current)) teardown();
      window.clearTimeout(dismissRef.current);
    },
    [teardown],
  );

  return {
    state,
    wait,
    downloading,
    // A recording needs no speech model.
    // A browser gives a page on plain http no microphone.
    available: paired ? window.isSecureContext : available || otherSource || Boolean(onRecording),
    starting,
    live,
    stream,
    start,
    finish,
    discard,
  };
}
