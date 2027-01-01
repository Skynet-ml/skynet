/** Stand-ins for the features that the app shell mounts, so a test mounts the shell alone. */
import * as React from "react";

const nothing = () => null;
const through = ({ children }: { children: React.ReactNode }) => <>{children}</>;

export const Sidebar = () => <button type="button" id="sidebar-button" />;
export const GeneralistPanelProvider = through;
export const WizardStateProvider = through;
export const isGeneralistAgentEnabled = () => true;
export const NotificationBell = () => <i id="bell" />;
export const ChatHistoryButton = nothing;
export const helpEntries = () => [];
export const openHelp = () => {};
export const useOwnPopOutChat = () => null;
export {
  nothing as BalanceChip,
  nothing as BrowserPrefsHost,
  nothing as GeneralistPanel,
  nothing as GlobalSearch,
  nothing as HelpHost,
  nothing as IntakeHost,
  nothing as InterfaceRelay,
  nothing as KeybindingsHost,
  nothing as LoadNotice,
  nothing as MoveChatHost,
  nothing as PageFolderPicker,
  nothing as QuitNoticeHost,
  nothing as ResourceModeSwitch,
  nothing as ShellNavControls,
};
export { through as JobsStreamProvider };
