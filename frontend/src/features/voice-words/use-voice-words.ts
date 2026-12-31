"use client";

import * as React from "react";

import { engineCall } from "@/features/local-engine";
import type { VoiceWord } from "@/features/local-engine/types";
import { useEngineReady } from "@/features/local-runtime";
import { setDictationWords } from "@/shared/ui/agent/dictation-cleanup";

type Words = readonly VoiceWord[];
const NONE: Words = [];

// What dictation writes now: the user's words, and the words of the project of the open chat.
let general: Words = NONE;
let open: { folder: string | null; words: Words } = { folder: null, words: NONE };

/** The newest list that each place saved, by its folder. */
const lastSaved = new Map<string | null, Words>();

function hold(folder: string | null, words: Words): Words {
  if (folder === null) general = words;
  else if (folder === open.folder) open = { folder, words };
  // The first match wins, so the project's own spelling comes before the general one.
  setDictationWords([...open.words, ...general]);
  return words;
}

/** The words of the user, or only the words that one project adds. */
export async function readVoiceWords(folder: string | null = null): Promise<Words> {
  const before = lastSaved.get(folder);
  const words = await engineCall<Words>("voiceWords", "list", ...(folder ? [folder] : []));
  const saved = lastSaved.get(folder);
  // A save that ended during the read is newer than the answer.
  return hold(folder, saved && saved !== before ? saved : words);
}

export async function saveVoiceWords(words: Words, folder: string | null = null): Promise<Words> {
  const saved = await engineCall<Words>("voiceWords", "save", words, ...(folder ? [folder] : []));
  lastSaved.set(folder, saved);
  return hold(folder, saved);
}

/**
 * Gives the user's word lists to the microphone of the chats, as soon as the engine can say them.
 *
 * Args:
 *   folder: The project folder of the open chat, or null for a chat without one.
 */
export function useVoiceWords(folder: string | null = null): void {
  const ready = useEngineReady();
  React.useEffect(() => {
    open = { folder, words: NONE };
    hold(null, general);
    if (!ready) return;
    // Without the lists, dictation still writes what it hears.
    readVoiceWords().catch(() => undefined);
    if (folder) readVoiceWords(folder).catch(() => undefined);
  }, [ready, folder]);
}
