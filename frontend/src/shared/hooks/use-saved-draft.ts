import * as React from "react";

/**
 * The text of a field that saves itself. `save` gives false when the save was refused: the saved value is
 * then the old one again, but the text of the user stays in the field.
 */
export function useSavedDraft(value: string, save: (next: string) => Promise<boolean>) {
  // Null while the field shows the saved value.
  const [draft, setDraft] = React.useState<string | null>(null);
  const commit = async (next: string) => {
    setDraft(next);
    if (next !== value && !(await save(next))) return;
    setDraft((now) => (now === next ? null : now));
  };
  return { text: draft ?? value, setText: setDraft, commit };
}
