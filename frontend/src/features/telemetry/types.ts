export type TelemetryLevel = "off" | "minimal" | "full";

export const DEFAULT_TELEMETRY: TelemetryLevel = "off";

export interface TelemetryRowProps {
  /** Null while the saved choice loads. */
  level: TelemetryLevel | null;
  onChange: (level: TelemetryLevel) => void;
}
