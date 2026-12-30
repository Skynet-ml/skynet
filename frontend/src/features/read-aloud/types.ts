export type ReadState = "idle" | "loading" | "playing" | "paused";

/** 1 is the normal speed. */
export const READ_SPEEDS = [0.75, 1, 1.25, 1.5] as const;
export type ReadSpeed = (typeof READ_SPEEDS)[number];

/** A voice of the operating system. */
export interface SystemVoice {
  id: string;
  name: string;
}

export interface ReadAloudSettingsValue {
  /** Off hides the button below the replies. */
  enabled: boolean;
  /** Null is the default voice of the system for the language of the reply. */
  voice: string | null;
  speed: ReadSpeed;
  skipCode: boolean;
}
