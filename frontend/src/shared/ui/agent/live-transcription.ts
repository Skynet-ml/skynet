import type { LiveTranscriptionSession } from "@/shared/lib/api";

/** One take's words: `final` never changes again, `partial` may still be corrected. */
export interface LiveText {
  final: string;
  partial: string;
}

interface StreamToken {
  text?: string;
  is_final?: boolean;
}

interface StreamMessage {
  tokens?: StreamToken[];
  finished?: boolean;
  error_code?: number;
  /** All the words so far, from an engine that can still change them. */
  text?: LiveText;
}

/** What this file uses of a socket, so that a stream over plain requests can stand in for one. */
export type LiveSocket = Pick<
  WebSocket,
  "send" | "close" | "bufferedAmount" | "onopen" | "onmessage" | "onerror" | "onclose"
>;

export interface LiveTranscription {
  /** Send the audio still in hand and wait for the last words. Null when the stream failed. */
  finish: () => Promise<string | null>;
  /** Drop the take. */
  close: () => void;
}

// Speech models accept any rate, and 16 kHz is what they use inside.
const SAMPLE_RATE = 16_000;
const FINISH_TIMEOUT_MS = 5_000;
// A dead network leaves the socket open while audio piles up in it.
const STALLED_SECONDS = 10;
// The languages both the app and the speech model know. An unknown hint is refused.
const HINT_LANGUAGES = new Set("ar de en es fa fr he hi it ja ko pt ru tr uk zh".split(" "));

/** Batches the mic into 50 ms blocks; a message asks for the block in progress. */
const WORKLET = `registerProcessor("mic-blocks", class extends AudioWorkletProcessor {
  constructor() {
    super();
    this.block = new Float32Array(Math.round(sampleRate / 20));
    this.used = 0;
    this.port.onmessage = () => {
      this.port.postMessage(this.block.slice(0, this.used));
      this.used = 0;
      this.port.postMessage(null);
    };
  }
  process(inputs) {
    const input = inputs[0][0];
    if (!input) return true;
    for (const sample of input) {
      this.block[this.used++] = sample;
      if (this.used === this.block.length) {
        this.port.postMessage(this.block.slice());
        this.used = 0;
      }
    }
    return true;
  }
});`;

/** Final tokens arrive once and append; the others replace the last guess. */
export function addTokens(text: LiveText, tokens: StreamToken[]): LiveText {
  let { final } = text;
  let partial = "";
  for (const token of tokens) {
    // Markers such as <end> and <fin> are not speech.
    if (!token.text || token.text === "<end>" || token.text === "<fin>") continue;
    if (token.is_final) final += token.text;
    else partial += token.text;
  }
  return { final, partial };
}

/** The mic's float samples as little-endian 16-bit PCM. */
export function toPcm16(samples: Float32Array): ArrayBuffer {
  const view = new DataView(new ArrayBuffer(samples.length * 2));
  samples.forEach((sample, i) => {
    const level = Math.max(-1, Math.min(1, sample));
    view.setInt16(i * 2, Math.round(level * 0x7fff), true);
  });
  return view.buffer as ArrayBuffer;
}

/** People dictate in the browser's languages as well as the app's. */
export function languageHints(locales: readonly string[]): string[] {
  const bases = locales.map((locale) => {
    const base = locale.toLowerCase().split("-")[0] ?? "";
    return base === "yue" ? "zh" : base === "iw" ? "he" : base;
  });
  return [...new Set(bases)].filter((base) => HINT_LANGUAGES.has(base));
}

/** False where the browser cannot stream the mic, so no key is asked for. */
export function canStreamLive(): boolean {
  return typeof WebSocket !== "undefined" && typeof AudioWorkletNode !== "undefined";
}

/**
 * Stream a mic to the speech provider and report the words as they come.
 * Audio recorded before the socket opens is kept and sent first. `onLost`
 * fires at most once, and never after `finish` or `close`.
 */
export function openLiveTranscription({
  stream,
  requestSession,
  hints,
  onText,
  onLost,
  finishTimeoutMs = FINISH_TIMEOUT_MS,
}: {
  stream: MediaStream;
  /** Gives the address of the stream, or a stream that is already open. */
  requestSession: (signal: AbortSignal) => Promise<LiveTranscriptionSession | LiveSocket>;
  hints: string[];
  onText: (text: LiveText) => void;
  onLost: () => void;
  finishTimeoutMs?: number;
}): LiveTranscription {
  const abort = new AbortController();
  let context: AudioContext | null = null;
  let node: AudioWorkletNode | null = null;
  let socket: LiveSocket | null = null;
  let ready = false;
  let waiting: ArrayBuffer[] = [];
  let text: LiveText = { final: "", partial: "" };
  let over = false;
  let ended = false;
  let micFlushed: (() => void) | null = null;
  let resolveFinish: ((text: string | null) => void) | null = null;

  const close = () => {
    if (over) return;
    over = true;
    abort.abort();
    waiting = [];
    node?.port.close();
    node?.disconnect();
    if (context && context.state !== "closed") void context.close();
    socket?.close();
    resolveFinish?.(null);
  };

  const lose = () => {
    if (over) return;
    const finishing = resolveFinish !== null;
    close();
    if (!finishing) onLost();
  };

  const send = (audio: ArrayBuffer) => {
    if (over || ended || audio.byteLength === 0) return;
    if (!ready || !socket) {
      waiting.push(audio);
      return;
    }
    socket.send(audio);
    // 16-bit audio at the context's own rate, which Firefox keeps at the mic's rate.
    if (socket.bufferedAmount > (context?.sampleRate ?? SAMPLE_RATE) * 2 * STALLED_SECONDS) lose();
  };

  const captureMic = async (): Promise<number> => {
    let source: MediaStreamAudioSourceNode;
    try {
      context = new AudioContext({ sampleRate: SAMPLE_RATE });
      source = context.createMediaStreamSource(stream);
    } catch {
      // Firefox refuses a context whose rate is not the mic's.
      void context?.close();
      context = new AudioContext();
      source = context.createMediaStreamSource(stream);
    }
    const audio = context;
    const url = URL.createObjectURL(new Blob([WORKLET], { type: "text/javascript" }));
    try {
      await audio.audioWorklet.addModule(url);
    } finally {
      URL.revokeObjectURL(url);
    }
    if (over) return audio.sampleRate;
    node = new AudioWorkletNode(audio, "mic-blocks");
    node.port.onmessage = (event: MessageEvent<Float32Array | null>) => {
      if (event.data) send(toPcm16(event.data));
      else micFlushed?.();
    };
    source.connect(node);
    // Only a node that leads to the output runs. This one writes silence.
    node.connect(audio.destination);
    void audio.resume();
    return audio.sampleRate;
  };

  const connect = async () => {
    const mic = captureMic();
    const [session, sampleRate] = await Promise.all([requestSession(abort.signal), mic]);
    const address = "api_key" in session ? session : null;
    const open = "api_key" in session ? null : session;
    if (over) {
      open?.close();
      return;
    }
    const ws: LiveSocket =
      open ??
      new WebSocket(address!.url, [address!.protocol ?? "soniox-api-key", address!.api_key]);
    socket = ws;
    const begin = () => {
      ws.send(
        JSON.stringify({
          model: address?.model,
          audio_format: "pcm_s16le",
          sample_rate: sampleRate,
          num_channels: 1,
          ...(hints.length > 0 && { language_hints: hints }),
        }),
      );
      ready = true;
      const early = waiting;
      waiting = [];
      for (const audio of early) ws.send(audio);
      openedResolve();
    };
    ws.onmessage = (event: MessageEvent<string>) => {
      if (over) return;
      const message = JSON.parse(event.data) as StreamMessage;
      if (message.error_code) {
        lose();
        return;
      }
      if (message.text) {
        text = message.text;
        onText(text);
      }
      if (message.tokens?.length) {
        text = addTokens(text, message.tokens);
        onText(text);
      }
      if (message.finished) {
        if (!resolveFinish) {
          lose();
          return;
        }
        resolveFinish(text.final + text.partial);
        close();
      }
    };
    ws.onerror = lose;
    ws.onclose = lose;
    if (open) begin();
    else ws.onopen = begin;
  };

  let openedResolve: () => void = () => {};
  const opened = new Promise<void>((resolve) => {
    openedResolve = resolve;
  });
  connect().catch(lose);

  const finish = () =>
    new Promise<string | null>((resolve) => {
      if (over) {
        resolve(null);
        return;
      }
      const timer = setTimeout(close, finishTimeoutMs);
      resolveFinish = (result) => {
        clearTimeout(timer);
        resolve(result);
      };
      const flushed = new Promise<void>((done) => {
        micFlushed = done;
        if (node) node.port.postMessage("flush");
        else done();
      });
      void Promise.all([flushed, opened]).then(() => {
        // An empty text frame ends the audio; the last words follow it.
        if (over) return;
        ended = true;
        socket?.send("");
      });
    });

  return { finish, close };
}
