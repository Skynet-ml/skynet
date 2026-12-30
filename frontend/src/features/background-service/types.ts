export type ServiceState =
  | { status: "loading" }
  | { status: "failed" }
  /** `other_home`: another copy of the app on this computer has the service. */
  | { status: "unavailable"; reason: "unsupported" | "other_home" }
  | { status: "off" }
  /** `updateReady`: a newer version is on the disk and starts with the next restart. */
  | { status: "running"; version: string; updateReady?: boolean }
  | { status: "broken"; logPath: string };

export type ServiceAction = "install" | "remove" | "restart" | "repair";

export interface BackgroundServiceRowProps {
  service: ServiceState;
  /** The action that runs now. */
  busy: ServiceAction | null;
  /** How many chats work now. A stop or a restart asks first when it is not zero. */
  workingChats: number;
  onAction: (action: ServiceAction) => void;
  onRetry: () => void;
}
