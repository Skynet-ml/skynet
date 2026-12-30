export type QuitShortcut = "direct" | "hold" | "double-click";

export interface DesktopSettings {
  quitShortcut: QuitShortcut;
  askBeforeDelete: boolean;
  askBeforeTerminalClose: boolean;
  stayInMenuBar: boolean;
  badge: boolean;
}

export const DEFAULT_DESKTOP_SETTINGS: DesktopSettings = {
  quitShortcut: "hold",
  askBeforeDelete: true,
  askBeforeTerminalClose: true,
  stayInMenuBar: false,
  badge: true,
};

export interface DesktopRowsProps {
  /** Null while the saved choices load. */
  settings: DesktopSettings | null;
  onChange: (patch: Partial<DesktopSettings>) => void;
}

export interface AskDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onConfirm: () => void;
  pending?: boolean;
}
