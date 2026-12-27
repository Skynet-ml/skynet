/**
 * The account's custom color theme, which the assistant sets with
 * `set_app_theme`: parse, cache, apply, and the pre-paint script.
 *
 * The server stores the theme on the account. This browser keeps a copy in
 * localStorage only so the head script can paint it before first render, with
 * no flash. Both copies are checked again before any CSS is written: every key
 * must be in the allow list and every value a 6-digit hex, because localStorage
 * and the stored JSON are user-writable and the keys become CSS property names.
 *
 * The theme sets variables on `<html>` and again on `.app-own-colors`
 * subtrees (approval and question cards, code blocks, the composer), which
 * declare the default palette in globals.css. So those parts follow the theme.
 */

export const CUSTOM_THEME_STORAGE_KEY = "app.prefs.custom-theme";
export const CUSTOM_THEME_STYLE_ID = "app-custom-theme";
export const CUSTOM_THEME_ATTR = "data-custom-theme";

// Keep in step with ALLOWED_VARS in backend/core/api/app_theme.py.
export const CUSTOM_THEME_VARS: readonly string[] = [
  "--background",
  "--bg",
  "--sidebar",
  "--card",
  "--surface-1",
  "--surface-2",
  "--secondary",
  "--muted",
  "--popover",
  "--surface-3",
  "--accent",
  "--sidebar-accent",
  "--foreground",
  "--text-1",
  "--card-foreground",
  "--popover-foreground",
  "--sidebar-foreground",
  "--accent-foreground",
  "--sidebar-accent-foreground",
  "--text-2",
  "--secondary-foreground",
  "--text-3",
  "--muted-foreground",
  "--border",
  "--input",
  "--border-subtle",
  "--sidebar-border",
  "--scrollbar-thumb",
  "--scrollbar-thumb-hover",
  "--primary",
  "--primary-hover",
  "--primary-fill",
  "--primary-foreground",
  "--ring",
  "--sidebar-primary",
  "--sidebar-primary-foreground",
  "--sidebar-ring",
  "--blue",
  "--blue-light",
  "--accent-muted",
  "--destructive",
  "--danger",
  "--danger-dim",
  "--danger-border",
  "--success",
  "--success-dim",
  "--success-border",
  "--warning",
  "--warning-dim",
  "--warning-border",
  "--info",
  "--diff-added",
  "--diff-removed",
  "--code-text",
  "--code-keyword",
  "--code-string",
  "--code-number",
  "--code-function",
  "--code-type",
  "--code-comment",
  "--code-punct",
  "--code-operator",
];

export type CustomThemeMode = "light" | "dark";

export interface CustomTheme {
  label: string | null;
  /** A one-mode look: the app paints this mode whatever the light/dark choice is. */
  only: CustomThemeMode | null;
  contrast: "normal" | "more";
  light: Record<string, string> | null;
  dark: Record<string, string> | null;
}

export interface BuiltCustomTheme {
  theme: CustomTheme;
  css: string;
}

/**
 * Check a theme and build its CSS. Self-contained on purpose: the head script
 * runs this same function from its source text, so it must not use anything
 * outside its own body.
 */
export function buildCustomTheme(
  raw: unknown,
  allowed: readonly string[],
): BuiltCustomTheme | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const input = raw as Record<string, unknown>;
  const only = input.only === undefined ? null : input.only;
  if (only !== null && only !== "light" && only !== "dark") return null;
  const label = input.label === undefined ? null : input.label;
  if (label !== null && (typeof label !== "string" || label.length > 64)) return null;
  const contrast = input.contrast === undefined ? "normal" : input.contrast;
  if (contrast !== "normal" && contrast !== "more") return null;
  const hex = /^#[0-9a-fA-F]{6}$/;
  const theme: Record<string, unknown> = { label, only, contrast, light: null, dark: null };
  let css = "";
  for (const mode of ["light", "dark"]) {
    const vars = input[mode];
    if (vars === null || vars === undefined) continue;
    if (typeof vars !== "object" || Array.isArray(vars)) return null;
    const keys = Object.keys(vars);
    if (keys.length === 0) return null;
    const clean: Record<string, string> = {};
    let body = "";
    for (const key of keys) {
      const value = (vars as Record<string, unknown>)[key];
      if (allowed.indexOf(key) < 0 || typeof value !== "string" || !hex.test(value)) return null;
      clean[key] = value;
      body += `${key}:${value};`;
    }
    theme[mode] = clean;
    // `.app-own-colors` parts declare the default palette again, so the theme
    // names them too: the composer and cards follow the chosen theme.
    const selector =
      mode === "dark" ? "html[data-custom-theme].dark" : "html[data-custom-theme]:not(.dark)";
    css += `${selector},${selector} .app-own-colors{${body}}`;
  }
  if (!css) return null;
  return { theme: theme as unknown as CustomTheme, css };
}

/** The checked theme, or null when any part of it is not valid. */
export function parseCustomTheme(raw: unknown): CustomTheme | null {
  const built = buildCustomTheme(raw, CUSTOM_THEME_VARS);
  return built ? built.theme : null;
}

/** Read the cached theme; storage can be absent or throw (private mode). */
export function readCustomTheme(): CustomTheme | null {
  try {
    const raw = window.localStorage.getItem(CUSTOM_THEME_STORAGE_KEY);
    return raw ? parseCustomTheme(JSON.parse(raw)) : null;
  } catch {
    return null;
  }
}

/** Cache the theme for the head script, or forget it. */
export function writeCustomTheme(theme: CustomTheme | null): void {
  try {
    if (theme) window.localStorage.setItem(CUSTOM_THEME_STORAGE_KEY, JSON.stringify(theme));
    else window.localStorage.removeItem(CUSTOM_THEME_STORAGE_KEY);
  } catch {
    /* storage unavailable: the theme still applies on this page */
  }
}

/** Write or remove the theme's style element; applies live, with no reload. */
export function applyCustomTheme(theme: CustomTheme | null): void {
  const root = document.documentElement;
  const existing = document.getElementById(CUSTOM_THEME_STYLE_ID);
  const built = theme ? buildCustomTheme(theme, CUSTOM_THEME_VARS) : null;
  if (!built) {
    existing?.remove();
    root.removeAttribute(CUSTOM_THEME_ATTR);
    return;
  }
  const style = existing ?? document.createElement("style");
  style.id = CUSTOM_THEME_STYLE_ID;
  style.textContent = built.css;
  if (!existing) document.head.appendChild(style);
  root.setAttribute(CUSTOM_THEME_ATTR, "");
}

/**
 * Inline `<head>` script, after the color theme script: paints the cached
 * custom theme before first render. A one-mode theme also sets the mode.
 */
export const CUSTOM_THEME_INIT_SCRIPT = `(function(){try{var raw=localStorage.getItem(${JSON.stringify(
  CUSTOM_THEME_STORAGE_KEY,
)});if(!raw)return;var built=(${buildCustomTheme.toString()})(JSON.parse(raw),${JSON.stringify(
  CUSTOM_THEME_VARS,
)});if(!built)return;var r=document.documentElement;var only=built.theme.only;if(only){r.classList.toggle("dark",only==="dark");r.style.colorScheme=only}var s=document.createElement("style");s.id=${JSON.stringify(
  CUSTOM_THEME_STYLE_ID,
)};s.textContent=built.css;document.head.appendChild(s);r.setAttribute(${JSON.stringify(
  CUSTOM_THEME_ATTR,
)},"")}catch(e){}})();`;
