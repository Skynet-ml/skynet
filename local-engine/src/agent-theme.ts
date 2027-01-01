/**
 * The look that an agent sets with T3's theme tools: its colors in the names of Skynet's own color variables, its style sheet, its
 * background picture and its layout of a chat row. The style sheet leaves without the declarations that can load a file.
 */
import type { Context } from "./context.ts";
import { fetchAsset } from "./media.ts";
import {
  BUILT_IN_THEMES,
  getThemeColorsForAppearance,
  parseThemeFile,
  themeColorToHex,
  themeCssValueFetches,
  themeCssWithoutDeclarations,
  WS_METHODS,
  type EnvironmentTheme,
  type ThemeColorRole,
  type ThemeColors,
  type ThemeDefinition,
} from "./t3.ts";
import type { AgentTheme, AgentThemeApi, AgentThemeColors } from "./types.ts";

/** Skynet's variable, then the T3 color that paints the same thing. */
const ROLES: Readonly<Record<string, ThemeColorRole>> = {
  "--background": "canvas",
  "--bg": "canvas",
  "--sidebar": "sidebar",
  "--card": "surface",
  "--surface-1": "surface",
  "--surface-2": "muted",
  "--secondary": "secondary",
  "--muted": "muted",
  "--popover": "surfaceOverlay",
  "--surface-3": "surfaceRaised",
  "--accent": "accentSurface",
  "--sidebar-accent": "sidebarRowActive",
  "--foreground": "text",
  "--text-1": "text",
  "--card-foreground": "text",
  "--popover-foreground": "text",
  "--sidebar-foreground": "sidebarForeground",
  "--accent-foreground": "accentSurfaceForeground",
  "--sidebar-accent-foreground": "sidebarForeground",
  "--text-2": "secondaryLabel",
  "--secondary-foreground": "secondaryForeground",
  "--text-3": "mutedForeground",
  "--muted-foreground": "mutedForeground",
  "--border": "border",
  "--input": "input",
  "--border-subtle": "border",
  "--sidebar-border": "sidebarBorder",
  "--scrollbar-thumb": "terminalScrollbar",
  "--scrollbar-thumb-hover": "terminalScrollbarHover",
  "--primary": "accent",
  "--primary-hover": "accent",
  "--primary-fill": "accent",
  "--primary-foreground": "accentForeground",
  "--ring": "focus",
  "--sidebar-primary": "accent",
  "--sidebar-primary-foreground": "accentForeground",
  "--sidebar-ring": "focus",
  "--destructive": "error",
  "--danger": "error",
  "--danger-dim": "errorSurface",
  "--warning": "warning",
  "--warning-dim": "warningSurface",
  "--code-text": "codeForeground",
};

/** A see-through color as the solid color that it makes on the page, because Skynet's themes hold solid colors only. */
function solid(color: string, page: string): string | null {
  const hex = themeColorToHex(color);
  if (!hex || hex.length === 7) return hex;
  const alpha = parseInt(hex.slice(7), 16) / 255;
  const channel = (at: number) => {
    const mixed = parseInt(hex.slice(at, at + 2), 16) * alpha + parseInt(page.slice(at, at + 2), 16) * (1 - alpha);
    return Math.round(mixed).toString(16).padStart(2, "0");
  };
  return `#${channel(1)}${channel(3)}${channel(5)}`;
}

function painted(colors: ThemeColors | null): AgentThemeColors | null {
  if (!colors) return null;
  const page = themeColorToHex(colors.canvas)?.slice(0, 7);
  if (!page) return null;
  const found = Object.entries(ROLES).flatMap(([name, role]) => {
    const color = solid(colors[role], page);
    return color ? [[name, color] as const] : [];
  });
  return Object.fromEntries(found);
}

/** T3's own reader fills in the colors that the agent left out. A file that T3 cannot read is no theme. */
function definition(theme: EnvironmentTheme): ThemeDefinition | null {
  const { [theme.appearance]: _same, ...variants } = theme.variants ?? {};
  try {
    return parseThemeFile({ ...theme, version: 1, colors: theme.colors ?? {}, variants });
  } catch {
    return null;
  }
}

interface ThemeSettings {
  readonly defaultTheme: string;
  readonly defaultThemeSetAt: string;
  readonly defaultAppearance: AgentTheme["appearance"];
  readonly defaultAppearanceSetAt: string;
  readonly defaultSidebarRowLayout: Readonly<Record<string, readonly string[]>>;
  readonly defaultSidebarRowLayoutSetAt: string;
}

function agentTheme(settings: ThemeSettings, published: readonly EnvironmentTheme[]): AgentTheme {
  const { defaultTheme: id } = settings;
  const own = published.find((theme) => theme.id === id);
  const theme = own ? definition(own) : (BUILT_IN_THEMES.find((one) => one.id === id) ?? null);
  const light = painted(theme && getThemeColorsForAppearance(theme, "light"));
  const dark = painted(theme && getThemeColorsForAppearance(theme, "dark"));
  return {
    id,
    setAt: settings.defaultThemeSetAt,
    colors: theme && (light || dark) ? { label: theme.label, light, dark } : null,
    // A theme and its file arrive one after the other: the id alone is not a look yet.
    css: themeCssWithoutDeclarations(own?.css ?? "", themeCssValueFetches),
    background: own?.background ?? "",
    missing: id !== "" && !light && !dark,
    appearance: settings.defaultAppearance,
    appearanceSetAt: settings.defaultAppearanceSetAt,
    rowLayout: settings.defaultSidebarRowLayout,
    rowLayoutSetAt: settings.defaultSidebarRowLayoutSetAt,
  };
}

export function createAgentTheme({ connection }: Context): AgentThemeApi {
  return {
    background: (themeId) => fetchAsset(connection, { _tag: "environment-theme-background", themeId }),

    watch(onChange, onError) {
      let settings: ThemeSettings | null = null;
      let published: readonly EnvironmentTheme[] = [];
      let last = "";
      return connection.subscribe(
        WS_METHODS.subscribeServerConfig,
        () => ({ environmentThemes: true }),
        (event) => {
          if (event.type === "snapshot") settings = event.config.settings;
          else if (event.type === "settingsUpdated") settings = event.payload.settings;
          else if (event.type === "environmentThemesUpdated") published = event.payload.themes;
          else return;
          if (!settings) return;
          const next = agentTheme(settings, published);
          const text = JSON.stringify(next);
          if (text === last) return;
          last = text;
          onChange(next);
        },
        onError,
      );
    },
  };
}
