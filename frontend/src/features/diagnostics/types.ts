import type {
  ComputerLoad,
  DiagnosticsHistory,
  HistoryMinutes,
  SlowSteps,
} from "@/features/local-engine/types";

export type { ComputerLoad, SlowSteps };
export type Monitor = DiagnosticsHistory["monitor"];
export type HeavyProcess = DiagnosticsHistory["processes"][number];

export interface ServiceInfo {
  version: string;
  system: string;
  /** Process id of the chat service. */
  pid: number;
  /** Null when the computer does not tell. */
  startedAt: string | null;
}

export interface ProcessInfo {
  pid: number;
  /** The name of the CLI or the tool, for example "Claude Code". */
  name: string;
  command: string;
  /** Percent of one processor core. */
  cpu: number;
  memoryBytes: number;
  /** False for the chat service itself: without it no chat works. */
  canStop: boolean;
}

export interface UsageSample {
  at: string;
  cpu: number;
  memoryBytes: number;
  /** Only the monitor of the service measures these. */
  readBytes?: number;
  writtenBytes?: number;
}

export interface ErrorInfo {
  id: string;
  /** The step of the chat service that failed. It never holds user text. */
  code?: string | null;
  message: string;
  count: number;
  lastAt: string;
}

export interface LogLine {
  id: string;
  at: string;
  level: "info" | "warning" | "error";
  message: string;
}

/** Minutes of history that the chart shows. */
export type HistoryWindow = HistoryMinutes;

export interface DiagnosticsData {
  checkedAt: string;
  service: ServiceInfo;
  processes: ProcessInfo[];
  samples: UsageSample[];
  /** What used most in the time of the chart. Empty without a monitor. */
  heavy: HeavyProcess[];
  /** Null when the service could not read its own files. */
  errors: ErrorInfo[] | null;
  logs: LogLine[] | null;
  slowSteps: SlowSteps | null;
  computer: ComputerLoad | null;
  /** Null when the service did not tell. */
  monitor: Monitor | null;
}
