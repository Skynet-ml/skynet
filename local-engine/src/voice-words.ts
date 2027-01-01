/**
 * The word list of dictation, which T3 shares with everyone who dictates on this computer. T3 itself never dictates here:
 * Skynet's own offline dictation reads the list and writes these spellings.
 */
import type { Context } from "./context.ts";
import { changeProjectSettings, projectSettings } from "./project-settings.ts";
import { projectFor } from "./project.ts";
import { WS_METHODS } from "./t3.ts";
import { LocalChatError, type VoiceWord, type VoiceWordsApi } from "./types.ts";

const MAX_WORDS = 100;
const MAX_ALIASES = 8;
const MAX_LENGTH = 50;

function spelling(value: unknown): string {
  const text = typeof value === "string" ? value.trim() : "";
  if (!text || text.length > MAX_LENGTH) throw new LocalChatError("invalid", `Each spelling is a text of 1 to ${MAX_LENGTH} characters.`);
  return text;
}

function checked(words: readonly VoiceWord[]): VoiceWord[] {
  if (!Array.isArray(words) || words.length > MAX_WORDS) throw new LocalChatError("invalid", `The list has ${MAX_WORDS} words or less.`);
  const list = words.map((word: VoiceWord) => {
    if (!Array.isArray(word?.aliases) || word.aliases.length > MAX_ALIASES) {
      throw new LocalChatError("invalid", `A word has ${MAX_ALIASES} other spellings or less.`);
    }
    return { term: spelling(word.term), aliases: word.aliases.map(spelling) };
  });
  // T3 compares them in the same way, but its refusal has no code.
  const keys = list.flatMap(({ term, aliases }) => [term, ...aliases]).map((text) => text.normalize("NFC").toLocaleLowerCase());
  if (new Set(keys).size < keys.length) throw new LocalChatError("invalid", "A spelling is in the list twice.");
  return list;
}

export function createVoiceWords(context: Context): VoiceWordsApi {
  const { connection, shell } = context;
  return {
    async list(folder) {
      if (folder === undefined) return (await connection.call(WS_METHODS.serverGetSettings, {})).speechProjectCustomWords;
      await shell.ready();
      return (await projectSettings(connection, shell.projectIdForFolder(folder) ?? "")).own.speechProjectCustomWords ?? [];
    },
    async save(words, folder) {
      const list = checked(words);
      if (folder === undefined) {
        const patch = { speechProjectCustomWords: list };
        return (await connection.call(WS_METHODS.serverUpdateSettings, { patch })).speechProjectCustomWords;
      }
      const project = await projectFor(context, folder);
      // No own words is no value of its own, so T3 reads the general list again.
      await changeProjectSettings(connection, project, { speechProjectCustomWords: list.length > 0 ? list : undefined });
      return (await projectSettings(connection, project)).own.speechProjectCustomWords ?? [];
    },
  };
}
