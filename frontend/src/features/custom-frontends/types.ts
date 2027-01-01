export interface CustomFrontendRowProps {
  /** The saved address or folder. Null: the interface of Skynet. */
  source: string | null;
  /** The saved source did not open, so the app shows the interface of Skynet. */
  unavailable: boolean;
  /** The sources that the user trusted before, the last one first. */
  recent?: readonly string[];
  /** The app looks for the saved source now. */
  checking: boolean;
  /** Runs after the user trusts the source. It opens in place of the app. */
  onUse: (source: string) => void;
  onRestore: () => void;
  onRetry: () => void;
}
