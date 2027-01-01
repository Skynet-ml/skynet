const MPEG = "audio/mpeg";
// One sample of silence.
const SILENCE =
  "data:audio/wav;base64,UklGRiYAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YQIAAAAAAA==";

/** The sound of one part of a reply, which plays while its bytes still arrive. */
export interface EngineAudio {
  push: (bytes: Uint8Array<ArrayBuffer>) => void;
  /** No more bytes come. */
  end: () => void;
  play: () => Promise<void>;
  pause: () => void;
  rate: (rate: number) => void;
  seconds: () => number;
  /** False when this moment is not here yet. */
  seek: (seconds: number) => boolean;
  /** Resolves at the end of the sound, and rejects when it cannot play. */
  finished: Promise<void>;
  close: () => void;
}

let element: HTMLAudioElement | null = null;

/** Safari lets a page play later only on the element that played during the click. */
export function allowSound(): void {
  element ??= new Audio();
  element.src = SILENCE;
  void element.play().catch(() => undefined);
}

export function openAudio(): EngineAudio {
  const audio = (element ??= new Audio());
  const streams = typeof MediaSource !== "undefined" && MediaSource.isTypeSupported(MPEG);
  const source = streams ? new MediaSource() : null;
  const parts: Array<Uint8Array<ArrayBuffer>> = [];
  let buffer: SourceBuffer | null = null;
  let ended = false;
  let url = "";
  let settle: { resolve: () => void; reject: (error: unknown) => void };
  const finished = new Promise<void>((resolve, reject) => (settle = { resolve, reject }));
  // The reader can close the sound before it waits for the end.
  finished.catch(() => undefined);
  const show = (object: Blob | MediaSource) => {
    url = URL.createObjectURL(object);
    audio.src = url;
  };
  // A source buffer takes one part at a time.
  const feed = () => {
    if (!source || !buffer || buffer.updating || source.readyState !== "open") return;
    const part = parts.shift();
    try {
      if (part) buffer.appendBuffer(part);
      else if (ended) source.endOfStream();
    } catch (error) {
      settle.reject(error);
    }
  };
  if (source) {
    source.addEventListener("sourceopen", () => {
      if (buffer) return;
      buffer = source.addSourceBuffer(MPEG);
      buffer.addEventListener("updateend", feed);
      feed();
    });
    show(source);
  }
  let ready: () => void = () => undefined;
  // Without streams the sound starts when all of it is here.
  const whole = source ? Promise.resolve() : new Promise<void>((resolve) => (ready = resolve));
  // The end of the silence can arrive after the new sound took its place.
  audio.onended = () => {
    if (audio.ended) settle.resolve();
  };
  audio.onerror = () => settle.reject(audio.error);
  let rate = 1;
  let open = true;
  return {
    push: (bytes) => {
      parts.push(bytes);
      feed();
    },
    end: () => {
      ended = true;
      if (source) return feed();
      show(new Blob(parts, { type: MPEG }));
      audio.playbackRate = rate;
      ready();
    },
    play: async () => {
      await whole;
      if (open) await audio.play();
    },
    pause: () => audio.pause(),
    rate: (next) => {
      rate = next;
      // The default rate outlives a new source; the rate now does not.
      audio.defaultPlaybackRate = next;
      audio.playbackRate = next;
    },
    seconds: () => audio.currentTime,
    seek: (seconds) => {
      const { buffered } = audio;
      for (let at = 0; at < buffered.length; at += 1) {
        if (buffered.start(at) <= seconds && seconds <= buffered.end(at)) {
          audio.currentTime = seconds;
          return true;
        }
      }
      return false;
    },
    finished,
    close: () => {
      open = false;
      audio.onended = null;
      audio.onerror = null;
      audio.pause();
      audio.removeAttribute("src");
      audio.load();
      if (url) URL.revokeObjectURL(url);
      settle.resolve();
    },
  };
}
