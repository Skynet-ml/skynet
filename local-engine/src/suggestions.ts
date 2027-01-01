/** What the user could write next. Claude and Codex predict it after a turn, with the chat's own account. */
import type { Context } from "./context.ts";
import { id, ORCHESTRATION, WS_METHODS } from "./t3.ts";
import type { SuggestionsApi } from "./types.ts";

export function createSuggestions({ connection }: Context): SuggestionsApi {
  return {
    watch: (chatId, onChange, onError) =>
      connection.subscribe(
        ORCHESTRATION.subscribePromptSuggestion,
        () => ({ threadId: id<never>(chatId) }),
        (suggestion) => onChange(suggestion && { turnId: suggestion.runId, text: suggestion.text }),
        onError,
      ),

    async enabled(on) {
      const settings =
        on == null
          ? await connection.call(WS_METHODS.serverGetSettings, {})
          : await connection.call(WS_METHODS.serverUpdateSettings, { patch: { promptSuggestionsEnabled: on } });
      return settings.promptSuggestionsEnabled;
    },
  };
}
