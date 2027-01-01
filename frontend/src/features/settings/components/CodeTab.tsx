"use client";

import { OwnerOnly } from "@/shared/ui/owner-only";
import * as React from "react";

import { ComputerLinksSection } from "@/features/computer-links";
import { DevicesSection } from "@/features/devices";
import { HomeWidgetsSection } from "@/features/home-widgets";
import { KeybindingsSection } from "@/features/keybindings";
import { EditorSettingRow } from "@/features/open-in-editor";
import { PhoneAccessSection } from "@/features/phone-access";
import { ConnectSection } from "@/features/t3-connect";
import {
  CODE_SIZE_MAX,
  CODE_SIZE_MIN,
  DARK_THEMES,
  DEFAULT_CODE_SIZE,
  LIGHT_THEMES,
  codePalette,
  safeFontFamily,
  setCodeAppearance,
  useCodeAppearance,
  type CodeAppearance,
  type CodePalette,
} from "@/shared/lib/code-appearance";
import { setCodeWrap, useCodeWrap } from "@/shared/lib/code-wrap";
import {
  SCROLLBACK_LINES,
  TERMINAL_SIZE,
  TERMINAL_SIZE_MAX,
  TERMINAL_SIZE_MIN,
  setDevicePrefs,
  useDevicePrefs,
  type DevicePrefs,
} from "@/shared/lib/device-prefs";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { msg } from "@/shared/lib/messages";
import { fontInstalled, quoteFont } from "@/shared/lib/own-fonts";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import {
  Copy,
  CursorText,
  GitDiff,
  Minus,
  Moon,
  Palette,
  PlusMinus,
  Pulse,
  Rows,
  Square,
  Sun,
  Terminal,
  TextAlignLeft,
  TextT,
} from "@/shared/ui/icons";
import { NumberInput } from "@/shared/ui/number-input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { Segmented } from "@/shared/ui/segmented";
import { SETTINGS_SELECT_CLASS, SettingsHeading, SettingsRow } from "@/shared/ui/settings-row";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";

import { FontRow } from "./FontRow";
import { DiffDefaultRows } from "./DiffDefaultRows";
import { PrefSelect, PrefSwitch } from "./PrefRows";
import { UpkeepSettings } from "./UpkeepSettings";
import { WorktreeSettings } from "./WorktreeSettings";

// Each font draws its name at its own width, so the width is fixed.
const TRIGGER = cn(TOUCH_FIELD_SM, SETTINGS_SELECT_CLASS, "sm:w-60");

type Mode = "light" | "dark";

// Diff tints for the preview. They follow the preview's own mode, not the app's.
const DIFF = {
  "red-green": {
    light: { add: "rgba(46,160,67,0.14)", del: "rgba(248,81,73,0.12)" },
    dark: { add: "rgba(46,160,67,0.22)", del: "rgba(248,81,73,0.2)" },
  },
  "blue-orange": {
    light: { add: "rgba(37,99,235,0.14)", del: "rgba(234,88,12,0.12)" },
    dark: { add: "rgba(96,165,250,0.22)", del: "rgba(251,146,60,0.2)" },
  },
} as const;
const BAR = {
  "red-green": { add: "#2ea043", del: "#f85149" },
  "blue-orange": { add: "#3b82f6", del: "#f97316" },
} as const;

/** One line of the preview diff: the number, the change bar or sign, and the code. */
function PreviewLine({
  mode,
  no,
  kind,
  signs,
  palette,
  children,
}: {
  mode: Mode;
  no: number;
  kind?: "add" | "del";
  signs: boolean;
  palette: CodePalette;
  children: React.ReactNode;
}) {
  const tint = kind && !signs;
  const { diffHues } = useDevicePrefs();
  return (
    <div className="flex" style={{ background: tint ? DIFF[diffHues][mode][kind] : undefined }}>
      <span
        className="w-8 shrink-0 select-none border-s-[3px] pe-2 text-end tabular-nums"
        style={{
          borderColor: tint ? BAR[diffHues][kind] : "transparent",
          color: palette.comment,
        }}
      >
        {no}
      </span>
      {signs && (
        <span className="w-4 shrink-0 select-none text-center" style={{ color: kind && BAR[diffHues][kind] }}>
          {kind === "add" ? "+" : kind === "del" ? "\u2212" : ""}
        </span>
      )}
      <span className={cn("whitespace-pre pe-3", signs ? "ps-1" : "ps-3")}>{children}</span>
    </div>
  );
}

/** A small diff in one theme, so the user sees the colors and markers before leaving. */
function Preview({
  mode,
  palette,
  font,
  size,
  signs,
}: {
  mode: Mode;
  palette: CodePalette;
  font: string;
  size: number;
  signs: boolean;
}) {
  const c = palette;
  const line = { mode, signs, palette };
  return (
    <div
      dir="ltr"
      aria-hidden
      className="overflow-x-auto rounded-lg border border-border py-2 leading-[1.6]"
      style={{
        background: c.bg,
        color: c.text,
        fontFamily: font ? `${font}, var(--font-mono)` : "var(--font-mono)",
        fontSize: size,
      }}
    >
      <PreviewLine {...line} no={1}>
        <span style={{ color: c.keyword }}>{"function "}</span>
        <span style={{ color: c.fn }}>{"greet"}</span>
        <span style={{ color: c.punct }}>(</span>
        {"name"}
        <span style={{ color: c.punct }}>: </span>
        <span style={{ color: c.type }}>{"string"}</span>
        <span style={{ color: c.punct }}>{") {"}</span>
      </PreviewLine>
      <PreviewLine {...line} no={2} kind="del">
        <span style={{ color: c.keyword }}>{"  return "}</span>
        <span style={{ color: c.string }}>{'"Hello, "'}</span>
        <span style={{ color: c.punct }}>{" + "}</span>
        {"name"}
        <span style={{ color: c.punct }}>;</span>
      </PreviewLine>
      <PreviewLine {...line} no={2} kind="add">
        <span style={{ color: c.keyword }}>{"  return "}</span>
        <span style={{ color: c.string }}>{"`Hello, ${name}!`"}</span>
        <span style={{ color: c.punct }}>;</span>
      </PreviewLine>
      <PreviewLine {...line} no={3}>
        <span style={{ color: c.punct }}>{"}"}</span>
      </PreviewLine>
    </div>
  );
}

/** A theme in one chip: its background with the keyword, string, function and type colors. */
function CodeSwatch({ palette: c }: { palette: CodePalette }) {
  return (
    <span
      aria-hidden
      className="flex h-5 shrink-0 items-center gap-1 rounded-md px-1.5 ring-1 ring-black/10 dark:ring-white/15"
      style={{ background: c.bg }}
    >
      {[c.keyword, c.string, c.fn, c.type].map((color, i) => (
        <span key={i} className="size-2" style={{ background: color }} />
      ))}
    </span>
  );
}

/** The theme select over its preview, as the Claude app shows it. */
function ThemeColumn({
  mode,
  prefs,
  font,
  size,
}: {
  mode: Mode;
  prefs: CodeAppearance;
  font: string;
  size: number;
}) {
  const themes = mode === "light" ? LIGHT_THEMES : DARK_THEMES;
  const Icon = mode === "light" ? Sun : Moon;
  return (
    <div className="flex min-w-0 flex-col gap-2">
      <Select value={prefs[mode]} onValueChange={(v) => setCodeAppearance({ [mode]: v })}>
        <SelectTrigger
          size="sm"
          aria-label={msg(
            mode === "light" ? "settings.code.light_theme" : "settings.code.dark_theme",
          )}
          className={cn(TOUCH_FIELD_SM, "w-full min-w-0")}
        >
          <span className="flex min-w-0 items-center gap-2">
            <Icon className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
            <SelectValue />
          </span>
        </SelectTrigger>
        <SelectContent>
          {themes.map((t) => (
            <SelectItem key={t.id} value={t.id}>
              <span className="flex min-w-0 items-center gap-2.5">
                <CodeSwatch palette={t.palette} />
                <span className="truncate">{t.name}</span>
              </span>
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      <Preview
        mode={mode}
        palette={codePalette(mode, prefs[mode])}
        font={font}
        size={size}
        signs={prefs.markers === "signs"}
      />
    </div>
  );
}

// The 20 most common coding fonts. The menu lists only the ones this device
// has, so a pick always changes the preview.
const MONO_FONTS = [
  "JetBrains Mono",
  "Fira Code",
  "Cascadia Code",
  "SF Mono",
  "Menlo",
  "Monaco",
  "Consolas",
  "Source Code Pro",
  "IBM Plex Mono",
  "Roboto Mono",
  "Ubuntu Mono",
  "Hack",
  "Inconsolata",
  "Iosevka",
  "Victor Mono",
  "Fira Mono",
  "DejaVu Sans Mono",
  "Space Mono",
  "Anonymous Pro",
  "Courier New",
];
// Brand font names are not translated.
const APP_MONO_FONT = "Geist Mono";
const DEFAULT_FONT = "default";

/** The code font: the app's font or a common coding font installed on this device. */
function FontField({ value }: { value: string }) {
  const [installed, setInstalled] = React.useState<string[]>([]);
  // Measuring needs a canvas, so it runs after mount.
  React.useEffect(() => setInstalled(MONO_FONTS.filter(fontInstalled)), []);
  // A font saved before this list existed still shows, so the menu never looks empty.
  const listed = value === "" || installed.some((f) => quoteFont(f) === value);

  return (
    <Select
      value={value || DEFAULT_FONT}
      onValueChange={(v) => setCodeAppearance({ font: v === DEFAULT_FONT ? "" : v })}
    >
      <SelectTrigger size="sm" aria-label={msg("settings.code.font")} className={TRIGGER}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={DEFAULT_FONT}>
          <span className="flex items-baseline gap-2">
            <span style={{ fontFamily: "var(--font-mono)" }}>{APP_MONO_FONT}</span>
            <span className="min-w-0 truncate text-xs text-muted-foreground">
              {msg("settings.code.font.default")}
            </span>
          </span>
        </SelectItem>
        {installed.map((f) => (
          <SelectItem key={f} value={quoteFont(f)}>
            <span style={{ fontFamily: quoteFont(f) }}>{f}</span>
          </SelectItem>
        ))}
        {!listed && (
          <SelectItem value={value}>
            <span style={{ fontFamily: safeFontFamily(value) }}>{value.replace(/^"|"$/g, "")}</span>
          </SelectItem>
        )}
      </SelectContent>
    </Select>
  );
}

/** The terminal's cursor, history and copying. Its colors are the code ones above, and its font until the user picks one. */
function TerminalSection() {
  const prefs = useDevicePrefs();
  const codeSize = useCodeAppearance().size || TERMINAL_SIZE;
  return (
    <section aria-labelledby="settings-terminal" className="border-t border-border/40 pt-4">
      <SettingsHeading icon={Terminal} id="settings-terminal">
        {msg("settings.terminal.title")}
      </SettingsHeading>
      <FontRow
        label={msg("settings.terminal.font")}
        description={msg("settings.terminal.font.description")}
        sizeLabel={msg("settings.terminal.size")}
        fontPref="terminalFont"
        font={prefs.terminalFont}
        size={prefs.terminalSize || codeSize}
        min={TERMINAL_SIZE_MIN}
        max={TERMINAL_SIZE_MAX}
        known={MONO_FONTS}
        // The code size again means that the terminal follows the code.
        onSize={(size) => setDevicePrefs({ terminalSize: size === codeSize ? 0 : size })}
      />
      <PrefSelect<DevicePrefs["cursorStyle"]>
        icon={CursorText}
        label={msg("settings.terminal.cursor")}
        description={msg("settings.terminal.cursor.description")}
        value={prefs.cursorStyle}
        options={[
          { value: "block", label: msg("settings.terminal.cursor.block"), icon: Square },
          { value: "bar", label: msg("settings.terminal.cursor.bar"), icon: CursorText },
          { value: "underline", label: msg("settings.terminal.cursor.underline"), icon: Minus },
        ]}
        onChange={(cursorStyle) => setDevicePrefs({ cursorStyle })}
      />
      <PrefSwitch
        icon={Pulse}
        label={msg("settings.terminal.blink")}
        description={msg("settings.terminal.blink.description")}
        checked={prefs.cursorBlink}
        onChange={(cursorBlink) => setDevicePrefs({ cursorBlink })}
      />
      <PrefSelect
        icon={Rows}
        label={msg("settings.terminal.scrollback")}
        description={msg("settings.terminal.scrollback.description")}
        value={String(prefs.scrollback)}
        options={SCROLLBACK_LINES.map((lines) => ({
          value: String(lines),
          label: lines.toLocaleString(getActiveIntlLocale()),
          icon: Rows,
        }))}
        onChange={(lines) => setDevicePrefs({ scrollback: Number(lines) })}
      />
      <PrefSwitch
        icon={Copy}
        label={msg("settings.terminal.copy")}
        description={msg("settings.terminal.copy.description")}
        checked={prefs.copyOnSelect}
        onChange={(copyOnSelect) => setDevicePrefs({ copyOnSelect })}
      />
    </section>
  );
}

/** Settings > Code: the code theme, font, size, diff markers and wrap, the terminal and the worktrees. */
export function CodeTab() {
  const seesPairings = usePairedMay("POST /local/engine/v1/phoneAccess/watch");
  const seesLinks = usePairedMay("POST /local/engine/v1/computerLinks/list");
  const prefs = useCodeAppearance();
  const wrap = useCodeWrap();
  const size = prefs.size || DEFAULT_CODE_SIZE;
  const shownFont = safeFontFamily(prefs.font);

  return (
    <div className="flex flex-col">
      <div className="grid gap-3 border-b border-border/40 py-3 sm:grid-cols-2">
        <ThemeColumn mode="light" prefs={prefs} font={shownFont} size={size} />
        <ThemeColumn mode="dark" prefs={prefs} font={shownFont} size={size} />
      </div>
      <SettingsRow
        icon={TextT}
        label={msg("settings.code.font")}
        description={msg("settings.code.font.description")}
      >
        <FontField value={prefs.font} />
      </SettingsRow>
      <SettingsRow
        icon={TextT}
        label={msg("settings.code.size")}
        description={msg("settings.code.size.description")}
      >
        <span className="flex items-center gap-2">
          <NumberInput
            size="sm"
            min={CODE_SIZE_MIN}
            max={CODE_SIZE_MAX}
            step={0.5}
            decimals={1}
            value={size}
            aria-label={msg("settings.code.size")}
            onChange={(next) => setCodeAppearance({ size: next })}
            className="w-28"
          />
          <span className="text-xs text-muted-foreground">{msg("settings.code.size.px")}</span>
        </span>
      </SettingsRow>
      <SettingsRow
        icon={GitDiff}
        label={msg("settings.code.markers")}
        description={msg("settings.code.markers.description")}
      >
        <Segmented<CodeAppearance["markers"]>
          size="sm"
          value={prefs.markers}
          onChange={(markers) => setCodeAppearance({ markers })}
          label={msg("settings.code.markers")}
          iconOnly
          options={[
            {
              value: "color",
              label: msg("settings.code.markers.color"),
              icon: <Palette className="size-4" aria-hidden="true" />,
              tip: msg("settings.code.markers.color"),
            },
            {
              value: "signs",
              label: msg("settings.code.markers.signs"),
              icon: <PlusMinus className="size-4" aria-hidden="true" />,
              tip: msg("settings.code.markers.signs"),
            },
          ]}
        />
      </SettingsRow>
      <PrefSwitch
        icon={TextAlignLeft}
        label={msg("settings.code.wrap")}
        description={msg("settings.code.wrap.description")}
        checked={wrap}
        onChange={setCodeWrap}
      />
      {isLocalMode() && <DiffDefaultRows />}
      {isLocalMode() && <EditorSettingRow />}
      {isLocalMode() && <TerminalSection />}
      {isLocalMode() && <WorktreeSettings />}
      {isLocalMode() && <UpkeepSettings />}
      {isLocalMode() && <DevicesSection />}
      {isLocalMode() && seesPairings && <PhoneAccessSection />}
      {isLocalMode() && seesLinks && <ComputerLinksSection />}
      {isLocalMode() && (
        <OwnerOnly>
          <ConnectSection />
        </OwnerOnly>
      )}
      {isLocalMode() && <HomeWidgetsSection />}
      {isLocalMode() && <KeybindingsSection />}
    </div>
  );
}
