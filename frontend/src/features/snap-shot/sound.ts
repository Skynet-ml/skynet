import type { SnapSound } from "./types";

/** Play the sound of a capture. It is made here from noise, so the app ships no sound file. */
export function playSnapSound(sound: SnapSound): void {
  if (sound === "off" || typeof AudioContext === "undefined") return;
  const context = new AudioContext();
  const seconds = sound === "whoosh" ? 0.35 : 0.04;
  const buffer = context.createBuffer(1, Math.ceil(context.sampleRate * seconds), context.sampleRate);
  const samples = buffer.getChannelData(0);
  for (let n = 0; n < samples.length; n++) samples[n] = Math.random() * 2 - 1;

  const noise = new AudioBufferSourceNode(context, { buffer });
  const filter = new BiquadFilterNode(context, { type: "bandpass", frequency: 500, Q: 1 });
  const volume = new GainNode(context, { gain: 0 });
  const start = context.currentTime;
  const peak = start + seconds * (sound === "whoosh" ? 0.4 : 0.1);
  filter.frequency.exponentialRampToValueAtTime(2_500, peak);
  volume.gain.linearRampToValueAtTime(0.25, peak);
  volume.gain.linearRampToValueAtTime(0, start + seconds);
  noise.connect(filter).connect(volume).connect(context.destination);
  noise.onended = () => void context.close();
  noise.start();
}
