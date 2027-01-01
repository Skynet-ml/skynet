export { UserPrefsProvider, useUserPrefs } from "./hooks/use-user-prefs";
export { SettingsModalProvider, useSettingsActions, useSettingsModal } from "./hooks/use-settings-modal";
export { useOpenMcpSetup } from "./hooks/use-open-mcp-setup";
export { SettingsModal } from "./components/SettingsModal.lazy";
export {
  composerSeed,
  parseAgentPreferencePatch,
  readPref,
  rememberComposerPick,
} from "./lib/prefs";
export { EngineLoadFailed } from "./components/EngineLoadFailed";
export { useEngineSetting } from "./hooks/use-engine-setting";
export { THEME_FOCUS } from "./lib/theme-focus";
export { SETTINGS_TABS, settingsSearchEntries } from "./lib/tabs";
export { reloadMods } from "./lib/mods-resource";
