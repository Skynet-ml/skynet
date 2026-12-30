export const DEFAULT_KEEP_AWAKE = true;

export interface KeepAwakeRowProps {
  /** Null while the saved choice loads. */
  on: boolean | null;
  onChange: (on: boolean) => void;
}
