import { engineCall } from "@/features/local-engine";
import type { MediaFile } from "@/features/local-engine/types";

/** The name that a theme's style sheet reads the picture by. */
const VARIABLE = "--theme-background-image";
const RETRY_MS = [1_000, 2_000, 4_000, 8_000];

/** Gives the picture beside a theme to its style sheet, until the returned function runs. */
export function showThemeBackground(themeId: string): () => void {
  let over = false;
  let url: string | null = null;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const root = document.documentElement;

  const load = async (tries: number) => {
    const file = await engineCall<MediaFile>("agentTheme", "background", themeId).catch(() => null);
    if (over) return;
    if (!file) {
      const wait = RETRY_MS[tries];
      if (wait !== undefined) timer = setTimeout(() => void load(tries + 1), wait);
      return;
    }
    if (!file.mimeType.startsWith("image/")) return;
    const bytes = Uint8Array.from(atob(file.base64), (char) => char.charCodeAt(0));
    url = URL.createObjectURL(new Blob([bytes], { type: file.mimeType }));
    root.style.setProperty(VARIABLE, `url("${url}")`);
  };
  void load(0);

  return () => {
    over = true;
    clearTimeout(timer);
    if (!url) return;
    root.style.removeProperty(VARIABLE);
    URL.revokeObjectURL(url);
  };
}
