export interface McpServer {
  name: string;
  /** The switch in the settings. It is the default of each folder and chat. */
  on: boolean;
}

/** Only the servers that differ from the level above. A missing name follows that level. */
export type McpOverrides = Readonly<Record<string, boolean>>;

export type McpScope = "chat" | "folder";
