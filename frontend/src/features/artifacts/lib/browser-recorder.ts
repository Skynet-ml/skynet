/*
 * A recording of a page of the built-in browser. The desktop app sends pictures of the page,
 * and this window draws them, with the pressed keys and mouse buttons, into a video file. The
 * recording belongs to no component, so it goes on while the pane hides or shows another chat.
 */

import { useSyncExternalStore } from "react";

import type { BrowserBridge, BrowserRecordingEvent } from "../tabs/browser-state";

const KEY_MS = 1200;
const PRESS_MS = 500;
const TYPES = ["video/webm;codecs=vp9", "video/webm;codecs=vp8", "video/webm"];

export interface RecordingOptions {
  rate: number;
  keys: boolean;
  mouse: boolean;
}

/** The recording that runs now: its page, or null until the desktop app names it. */
export interface Recording {
  tabId: string | null;
}

let current: Recording | null = null;
let finish: (() => void) | null = null;
const listeners = new Set<() => void>();

function show(next: Recording | null) {
  current = next;
  listeners.forEach((listener) => listener());
}

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};

export const useRecording = (): Recording | null =>
  useSyncExternalStore(subscribe, () => current, () => null);

/** Whether this window and this desktop app can record a page. */
export const canRecord = (bridge: BrowserBridge): boolean =>
  Boolean(bridge.record && bridge.onRecording) &&
  typeof MediaRecorder !== "undefined" &&
  typeof HTMLCanvasElement.prototype.captureStream === "function";

/**
 * Record the page that shows until `stopRecording` or until the page closes.
 *
 * Returns:
 *   The video, or null when it did not start or has no picture.
 */
export async function recordPage(
  bridge: BrowserBridge,
  options: RecordingOptions,
): Promise<Blob | null> {
  if (current || !bridge.record || !bridge.onRecording) return null;
  show({ tabId: null });
  const canvas = document.createElement("canvas");
  const image = new Image();
  const chunks: Blob[] = [];
  let recorder: MediaRecorder | null = null;
  let timer = 0;
  let scale = 1;
  let label = { text: "", until: 0 };
  let press = { x: 0, y: 0, until: 0 };

  const draw = () => {
    const paint = canvas.getContext("2d");
    if (!paint) return;
    const now = Date.now();
    paint.drawImage(image, 0, 0, canvas.width, canvas.height);
    if (press.until > now) {
      paint.beginPath();
      paint.arc(press.x * scale, press.y * scale, 16 * scale, 0, Math.PI * 2);
      paint.fillStyle = "rgba(59, 130, 246, 0.35)";
      paint.fill();
      paint.lineWidth = 2 * scale;
      paint.strokeStyle = "rgb(59, 130, 246)";
      paint.stroke();
    }
    if (label.until > now) {
      const size = 18 * scale;
      paint.font = `600 ${size}px sans-serif`;
      const width = paint.measureText(label.text).width + size * 1.4;
      const x = (canvas.width - width) / 2;
      const y = canvas.height - size * 3;
      paint.fillStyle = "rgba(0, 0, 0, 0.75)";
      paint.fillRect(x, y, width, size * 1.8);
      paint.fillStyle = "white";
      paint.textBaseline = "middle";
      paint.fillText(label.text, x + size * 0.7, y + size * 0.9);
    }
  };

  let done: (video: Blob | null) => void = () => undefined;
  const result = new Promise<Blob | null>((resolve) => {
    done = resolve;
  });
  let ran = false;
  let over = false;
  const end = () => {
    if (over) return;
    over = true;
    void bridge.record?.({ on: false, keys: false, mouse: false }).catch(() => undefined);
    if (recorder && recorder.state !== "inactive") recorder.stop();
    // A recorder that failed still sends its last part, and its stop then gives the video.
    else if (!ran) done(null);
  };
  const begin = (width: number) => {
    // The video formats take only even sizes.
    canvas.width = Math.max(2, image.naturalWidth & ~1);
    canvas.height = Math.max(2, image.naturalHeight & ~1);
    scale = width > 0 ? canvas.width / width : 1;
    draw();
    const mimeType = TYPES.find((type) => MediaRecorder.isTypeSupported(type));
    recorder = new MediaRecorder(canvas.captureStream(options.rate), mimeType ? { mimeType } : {});
    recorder.ondataavailable = ({ data }) => data.size && chunks.push(data);
    recorder.onstop = () => done(chunks.length ? new Blob(chunks, { type: "video/webm" }) : null);
    recorder.onerror = end;
    recorder.start(1000);
    ran = true;
    // A page that stands still sends no pictures, but the video must go on.
    timer = window.setInterval(draw, 1000 / options.rate);
  };
  const onEvent = (event: BrowserRecordingEvent) => {
    if (over) return;
    if (event.type === "ended") end();
    else if (event.type === "key") label = { text: event.label, until: Date.now() + KEY_MS };
    else if (event.type === "press") press = { x: event.x, y: event.y, until: Date.now() + PRESS_MS };
    else {
      image.onload = () => {
        if (over) return;
        if (recorder) return;
        try {
          begin(event.width);
        } catch {
          end();
        }
      };
      image.src = `data:image/jpeg;base64,${event.data}`;
    }
  };
  const unlisten = bridge.onRecording(onEvent);
  finish = end;
  try {
    const { keys, mouse } = options;
    const started = await bridge.record({ on: true, keys, mouse });
    if (started.error || !started.tabId) end();
    else if (!over) show({ tabId: started.tabId });
    return await result;
  } catch {
    end();
    return null;
  } finally {
    window.clearInterval(timer);
    unlisten();
    finish = null;
    show(null);
  }
}

/** Ends the recording; `recordPage` then gives the video. */
export const stopRecording = (): void => finish?.();

/** Saves a video in the user's downloads. */
export function saveVideo(video: Blob): void {
  const url = URL.createObjectURL(video);
  const link = document.createElement("a");
  link.href = url;
  link.download = `browser-${new Date().toISOString().slice(0, 19).replace(/[T:]/g, "-")}.webm`;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
}
