/** The fonts that the user can pick for the interface, the message box and the terminal. */

const SAMPLE = "mmmmmmmmmmlli1WQ@#0O";

/** Quote a family name for CSS, so names with spaces or digits work. */
export function quoteFont(name: string): string {
  return `"${name}"`;
}

/** Tell whether this device draws text in a font: its width differs from a fallback's. */
export function fontInstalled(name: string): boolean {
  const ctx = document.createElement("canvas").getContext("2d");
  if (!ctx) return true;
  return ["monospace", "serif", "sans-serif"].some((fallback) => {
    ctx.font = `72px ${fallback}`;
    const width = ctx.measureText(SAMPLE).width;
    ctx.font = `72px ${quoteFont(name)}, ${fallback}`;
    return ctx.measureText(SAMPLE).width !== width;
  });
}

let families: Promise<string[]> | null = null;

/**
 * The font families of this device. The browser answers only after a click, and may ask the user.
 *
 * Returns:
 *   The names in order, or an empty list when the browser does not say them.
 */
export function deviceFonts(): Promise<string[]> {
  const query = (window as Window & { queryLocalFonts?: () => Promise<ReadonlyArray<{ family: string }>> })
    .queryLocalFonts;
  if (typeof query !== "function") return Promise.resolve([]);
  families ??= query.call(window).then(
    (fonts) =>
      [...new Set(fonts.map((font) => font.family))]
        // macOS keeps faces with a leading dot for itself; web pages often cannot draw them.
        .filter((family) => !family.startsWith("."))
        .sort((a, b) => a.localeCompare(b)),
    () => [],
  );
  const asked = families;
  // A refusal is not kept: the user can allow it later.
  void asked.then((found) => {
    if (found.length === 0 && families === asked) families = null;
  });
  return asked;
}
