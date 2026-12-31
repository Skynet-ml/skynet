"use client";

import * as React from "react";
import { DirectionProvider } from "@radix-ui/react-direction";
import { MotionConfig } from "motion/react";
import { SessionContext } from "next-auth/react";
import { useCommandKey } from "@/shared/hooks/use-command-key";
import { onLinkChange } from "@/shared/hooks/use-linked-account";
import { getAppTheme } from "@/shared/lib/api";
import { dirForLocale } from "@/shared/lib/locale";
import { useLocale } from "@/shared/providers/locale-provider";
import {
  COLOR_THEMES,
  COLOR_THEME_STORAGE_KEY,
  applyResolvedColorTheme,
  readColorTheme,
  resolveColorTheme,
  watchSystemColorScheme,
  watchTabIcon,
  writeColorTheme,
  type ColorTheme,
  type ResolvedColorTheme,
} from "@/shared/lib/color-theme";
import {
  CUSTOM_THEME_STORAGE_KEY,
  applyCustomTheme,
  parseCustomTheme,
  readCustomTheme,
  writeCustomTheme,
  type CustomTheme,
} from "@/shared/lib/custom-theme";

interface ColorThemeContextValue {
  /** The stored choice: System, Light, Gray or Dark. */
  theme: ColorTheme;
  /** What is painted right now. */
  resolved: ResolvedColorTheme;
  setTheme: (theme: ColorTheme) => void;
  /** The account's custom color theme (set by the assistant), or null. */
  customTheme: CustomTheme | null;
  /** Apply and cache a theme the server already stores; null brings back the app's own colors. */
  setCustomTheme: (theme: CustomTheme | null) => void;
}

const ColorThemeContext = React.createContext<ColorThemeContextValue | null>(null);

function useColorThemeState(): ColorThemeContextValue {
  // The server can't see the stored choice, so the first render assumes the
  // default; the head script already painted the right theme, and the effect
  // below syncs this state to it right after hydration.
  const [theme, setThemeState] = React.useState<ColorTheme>("system");
  const [resolved, setResolved] = React.useState<ResolvedColorTheme>("light");
  const [loaded, setLoaded] = React.useState(false);
  const [customTheme, setCustomThemeState] = React.useState<CustomTheme | null>(null);
  // The context, not useSession: pages without a session provider (downloads,
  // tests) still render the theme, and only skip the account read.
  const sessionStatus = React.useContext(SessionContext)?.status;

  React.useEffect(() => {
    setThemeState(readColorTheme());
    setCustomThemeState(readCustomTheme());
    setLoaded(true);
  }, []);

  // Goes up on each theme change and each account read, so a slow read that
  // started before a newer change does not bring the old theme back.
  const version = React.useRef(0);

  const setCustomTheme = React.useCallback((next: CustomTheme | null) => {
    version.current += 1;
    const clean = parseCustomTheme(next);
    writeCustomTheme(clean);
    applyCustomTheme(clean);
    setCustomThemeState(clean);
  }, []);

  // The account holds the theme; the cache only paints it early. A failed read
  // keeps the cache, so an offline start still shows the last theme. A link
  // change of the Mac app changes the account that holds it. A sign-out forgets
  // it, so the next person here does not get it.
  React.useEffect(() => {
    if (sessionStatus === "unauthenticated") setCustomTheme(null);
    if (sessionStatus !== "authenticated") return;
    const read = () => {
      const mine = ++version.current;
      getAppTheme()
        .then((reply) => {
          if (version.current === mine) setCustomTheme(parseCustomTheme(reply.custom_theme));
        })
        .catch(() => {});
    };
    read();
    const stop = onLinkChange(read);
    return () => {
      stop();
      version.current += 1;
    };
  }, [sessionStatus, setCustomTheme]);

  const only = customTheme?.only ?? null;

  React.useEffect(() => {
    // Until the stored choice is read, the head script's paint stands; applying
    // the "system" placeholder here would flash the wrong theme for a frame.
    if (!loaded) return;
    const apply = () => {
      // A one-mode custom theme paints its mode; the stored choice stays, so
      // removing the theme brings that choice back.
      const next = only ?? resolveColorTheme(theme);
      applyResolvedColorTheme(next);
      setResolved(next);
    };
    apply();
    if (theme !== "system" || only) return;
    return watchSystemColorScheme(apply);
  }, [theme, loaded, only]);

  React.useEffect(() => watchTabIcon(), []);

  // Another tab changed the choice: follow it.
  React.useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (e.key === COLOR_THEME_STORAGE_KEY || e.key === null) setThemeState(readColorTheme());
      if (e.key === CUSTOM_THEME_STORAGE_KEY || e.key === null) {
        version.current += 1;
        const next = readCustomTheme();
        applyCustomTheme(next);
        setCustomThemeState(next);
      }
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  const setTheme = React.useCallback((next: ColorTheme) => {
    writeColorTheme(next);
    setThemeState(next);
  }, []);
  useCommandKey("appearance.cycle", () =>
    setTheme(COLOR_THEMES[(COLOR_THEMES.indexOf(theme) + 1) % COLOR_THEMES.length]!),
  );

  return React.useMemo(
    () => ({ theme, resolved, setTheme, customTheme, setCustomTheme }),
    [theme, resolved, setTheme, customTheme, setCustomTheme],
  );
}

export function ThemeProvider({ children }: { children: React.ReactNode }) {
  const { locale } = useLocale();
  const colorTheme = useColorThemeState();
  return (
    <ColorThemeContext.Provider value={colorTheme}>
      <DirectionProvider dir={dirForLocale(locale)}>
        {/* Motion defaults to "never"; "user" honours the OS reduced-motion setting. */}
        <MotionConfig reducedMotion="user">{children}</MotionConfig>
      </DirectionProvider>
    </ColorThemeContext.Provider>
  );
}

/** The color theme choice and its setter; must sit under ThemeProvider. */
export function useColorTheme(): ColorThemeContextValue {
  const ctx = React.useContext(ColorThemeContext);
  if (!ctx) throw new Error("useColorTheme must be used within ThemeProvider");
  return ctx;
}
