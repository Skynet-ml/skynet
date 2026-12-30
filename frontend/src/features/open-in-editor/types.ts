import type { EditorList } from "@/shared/lib/desktop-editors";

export interface OpenInEditorProps {
  /** The installed editors and the last choice, from the desktop app. */
  list: EditorList;
  /** The name of the system's file manager, such as "Finder". */
  fileManager: string;
  /** Open the menu's file, diff or folder in this editor. The editor becomes the last choice. */
  onOpen: (editorId: string) => void;
  onShowInFiles: () => void;
}
