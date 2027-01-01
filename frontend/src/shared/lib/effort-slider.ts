// The effort slider's stops and keys. Kept free of React so `node --test` covers them.

/**
 * A saved effort as a model with these `levels` runs it. Only a local CLI's
 * model lists "ultra", "ultrathink" and "persistent"; the backend runs a hosted model at its top
 * level for them and for "ultracode", so they read as "max" there. "none" now uses the
 * model default instead of a separate reasoning-off stop.
 */
export function liveEffort(effort: string | null, levels: readonly string[] = []): string | null {
  if (effort === "none") return null;
  if (effort === "ultracode") return "max";
  if (effort !== "ultra" && effort !== "ultrathink" && effort !== "persistent") return effort;
  return levels.includes(effort) ? effort : "max";
}

/**
 * The saved effort that a new composer starts with. For a local CLI's model (`cli`) it stays as saved: the
 * model's levels are not known yet, and the turn itself finds the level or the switch for it.
 */
export function seedEffort(effort: string | null, cli: boolean): string | null {
  return cli && effort !== "none" ? effort : liveEffort(effort);
}

/**
 * The level a CLI model runs for a saved effort, as the backend maps it: Max
 * (and a level that reads as Max) on a model whose top level is lower runs at that top
 * level. A level the CLI does not take ("none", or one saved for another
 * model) runs the CLI's default, `null`.
 */
export function cliEffort(effort: string | null, levels: readonly string[]): string | null {
  const live = liveEffort(effort, levels);
  // "ultrathink" changes the prompt and not the effort, so it is never in the place of Max.
  if (live === "max" && !levels.includes("max")) return levels.filter((level) => level !== "ultrathink").at(-1) ?? null;
  return live && levels.includes(live) ? live : null;
}

/**
 * The slider's stops, weakest first: the model default (`null`), then each
 * level. A model whose default runs without thinking has no default stop
 * (`withDefault` false): its thinking switch is the off level.
 */
export function sliderStops(efforts: readonly string[], withDefault = true): Array<string | null> {
  return withDefault ? [null, ...efforts] : [...efforts];
}

/**
 * The stop a key press moves the slider to, or `undefined` for a key the
 * slider does not handle. In a right-to-left page the track runs from the
 * right, so Left moves up and Right moves down; Up and Down never flip.
 */
export function stepEffort(
  efforts: readonly string[],
  current: string | null,
  key: string,
  rtl: boolean,
  withDefault = true,
): string | null | undefined {
  const stops = sliderStops(efforts, withDefault);
  // A saved level the model does not take sits on the default stop.
  const at = Math.max(0, stops.indexOf(current));
  const up = rtl ? "ArrowLeft" : "ArrowRight";
  const down = rtl ? "ArrowRight" : "ArrowLeft";
  let next: number;
  if (key === up || key === "ArrowUp") next = at + 1;
  else if (key === down || key === "ArrowDown") next = at - 1;
  else if (key === "Home") next = 0;
  else if (key === "End") next = stops.length - 1;
  else return undefined;
  return stops[Math.min(stops.length - 1, Math.max(0, next))];
}

/** How far along the track `level` sits, from 0 (first stop) to 1 (top stop). */
export function effortFill(
  efforts: readonly string[],
  level: string | null,
  withDefault = true,
): number {
  const stops = sliderStops(efforts, withDefault);
  if (stops.length < 2) return 0;
  return Math.max(0, stops.indexOf(level)) / (stops.length - 1);
}

/**
 * The fill's motion for a fill fraction: a light band sweeps along the fill,
 * slow and faint at low effort, fast and bright at the top stop. `null` at the
 * model default, where the fill is only the cap under the thumb.
 */
export function fillMotion(fill: number): { seconds: number; strength: number } | null {
  if (!(fill > 0)) return null;
  const t = Math.min(1, fill);
  const round = (n: number) => Math.round(n * 100) / 100;
  return { seconds: round(5 - 3.6 * t), strength: round(0.18 + 0.2 * t) };
}

/**
 * How charged the slider looks at `level`. `heat` runs from 0 (the default and
 * the lowest level, a plain neutral fill) to 1 (the top level). Only the top
 * two levels throw sparks and pulse, the top one more. Each step up flashes
 * and sprays sparks (`spray`). Reduced motion keeps only the heat, so the
 * color and the still glow still show the level.
 */
export function effortCharge(
  efforts: readonly string[],
  level: string | null,
  reducedMotion: boolean,
): { heat: number; sparks: number; pulse: boolean; spray: number } {
  const levels = efforts.length;
  const at = Math.max(0, sliderStops(efforts).indexOf(level));
  const heat = levels < 2 || at < 2 ? 0 : Math.round(((at - 1) / (levels - 1)) * 100) / 100;
  if (reducedMotion) return { heat, sparks: 0, pulse: false, spray: 0 };
  // A model with only two levels has no middle, so only its top level sparks.
  const sparks = at === levels && levels >= 2 ? 6 : at === levels - 1 && levels >= 3 ? 2 : 0;
  const spray = heat > 0 ? 2 + Math.round(heat * 4) : 0;
  return { heat, sparks, pulse: sparks > 0, spray };
}
/** Send fast mode for OpenRouter turns, including the server default.
 * The backend checks the resolved model's support before applying it. */
export function sentFastMode(fast: boolean, sent: string | null): boolean {
  return fast && (sent === null || sent.startsWith("openrouter/"));
}
