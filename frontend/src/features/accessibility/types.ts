export type Announcements = "status" | "messages" | "everything";

export interface AccessibilitySettings {
  announcements: Announcements;
  statusInWindowTitle: boolean;
  /** Percent, 50 to 200. */
  contrast: number;
}

export const DEFAULT_ACCESSIBILITY: AccessibilitySettings = {
  announcements: "status",
  statusInWindowTitle: false,
  contrast: 100,
};

export interface AccessibilityRowsProps {
  /** Null while the saved choices load. */
  settings: AccessibilitySettings | null;
  onChange: (patch: Partial<AccessibilitySettings>) => void;
}
