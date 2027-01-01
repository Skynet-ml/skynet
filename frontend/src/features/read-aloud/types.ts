import type { VoiceSource } from "@/features/local-engine/types";
import type { EngineVoices } from "./engine-voices";

export type ReadState = "idle" | "loading" | "playing" | "paused";

/** 1 is the normal speed. */
export const READ_SPEEDS = [0.75, 1, 1.25, 1.5] as const;
export type ReadSpeed = (typeof READ_SPEEDS)[number];

export const VOICE_SOURCES: readonly VoiceSource[] = ["engine", "xai", "openrouter", "elevenlabs"];

/** A voice of the operating system. */
export interface SystemVoice {
  id: string;
  name: string;
}

/** The empty text is the operating system, which stays until the user picks another source. */
export type ReadSource = "" | VoiceSource;

export interface ReadAloudSettingsValue {
  /** Off hides the button below the replies. */
  enabled: boolean;
  /** Null is the default voice of the system for the language of the reply. */
  voice: string | null;
  source: ReadSource;
  /** The pick for each other source. */
  voices: EngineVoices;
  speed: ReadSpeed;
  skipCode: boolean;
}
