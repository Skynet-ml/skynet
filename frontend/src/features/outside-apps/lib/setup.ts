const NAME = "skynet";

/** The commands that connect a known app to the address. The names are products, so they have no translation. */
export const setupCommands = (url: string): ReadonlyArray<{ app: string; commands: string }> => [
  {
    app: "OpenClaw",
    commands: [
      "openclaw gateway stop",
      `openclaw mcp add ${NAME} --url ${url} --transport streamable-http --auth oauth`,
      `openclaw mcp login ${NAME}`,
      "openclaw gateway start",
    ].join("\n"),
  },
  {
    app: "Hermes Agent",
    // The app waits for the user's answer in Skynet, so its limit is longer than the time to answer.
    commands: `hermes mcp add ${NAME} --url ${url} --auth oauth --connect-timeout 315`,
  },
];
