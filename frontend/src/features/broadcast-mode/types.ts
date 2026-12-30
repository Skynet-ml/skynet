export const DEFAULT_BROADCAST_MODE = false;

export interface BroadcastModeRowProps {
  /** Null while the saved choice loads. */
  on: boolean | null;
  onChange: (on: boolean) => void;
}
