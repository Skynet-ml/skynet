// The built-in commands that a CLI runs only in its own terminal, so the list it gives at run time
// can leave them out. `cliCommands` merges a table with that list, and the list wins.
//
// Each table names the version it was read from. A command that a newer version adds needs no row:
// it is in the CLI's own list, or it goes to the backend, which checks it with that list.

/** The control of this app for a CLI's command: a command of this app, or a screen with no command. */
export type CliControl =
  | "new"
  | "resume"
  | "name"
  | "model"
  | "thinking"
  | "settings"
  | "login"
  | "logout"
  | "copy"
  | "export"
  | "hotkeys"
  | "fork"
  | "chat"
  | "fast"
  | "usage"
  | "mcp"
  | "permissions"
  | "attach"
  | "rewind";

/** What a command name does in this app. A name means the same in every table that has it in `mapped`. */
export const CLI_CONTROLS: Readonly<Record<string, CliControl>> = {
  clear: "new",
  new: "new",
  resume: "resume",
  sessions: "resume",
  rename: "name",
  model: "model",
  models: "model",
  effort: "thinking",
  variants: "thinking",
  fast: "fast",
  config: "settings",
  settings: "settings",
  login: "login",
  connect: "login",
  logout: "logout",
  copy: "copy",
  export: "export",
  help: "hotkeys",
  fork: "fork",
  status: "chat",
  usage: "usage",
  stats: "usage",
  credits: "usage",
  mcp: "mcp",
  mcps: "mcp",
  permissions: "permissions",
  allowlist: "permissions",
  mention: "attach",
  image: "attach",
  paste: "attach",
  skills: "attach",
  rewind: "rewind",
  undo: "rewind",
};

/**
 * The controls that hold a setting of the chat itself. The CLI's own command would change only the
 * CLI's session, so the chat would show another model or other messages than the CLI has.
 */
export const CHAT_CONTROLS: ReadonlySet<CliControl> = new Set([
  "new",
  "resume",
  "model",
  "thinking",
  "fast",
  "permissions",
  "rewind",
]);

export interface CliCommandTable {
  /** Commands with a control here, as "name/alias". */
  mapped: string;
  /** Commands with no control here, as "name/alias". */
  terminal: string;
  /** Commands that the CLI runs from a message but does not list. */
  unlisted?: string;
}

export const CLI_COMMAND_TABLES: Readonly<Record<string, CliCommandTable>> = {
  // Claude Code 2.1.358
  "claude-code": {
    mapped:
      "clear/reset/new resume/continue rewind/checkpoint/undo model effort fast rename config/settings " +
      "usage/cost/stats status mcp copy export help login logout permissions/allowed-tools",
    terminal:
      "artifacts background/bg buddy bug/share chrome desktop/app diff exit/quit feedback focus heapdump hooks " +
      "ide install-github-app install-slack-app keybindings memory mobile/ios/android passes powerup " +
      "privacy-settings radio rate-limit-options remote-control/rc remote-env restart/update sandbox " +
      "scroll-speed setup-bedrock setup-vertex statusline stickers stop teleport/tp terminal-setup theme tui " +
      "upgrade usage-credits voice web-setup workflows",
  },
  // Codex 0.180.0
  "codex-cli": {
    mapped:
      "clear/new resume fork model config permissions rename status usage mcp copy export mention skills logout",
    terminal:
      "agents app approve apps archive daemon debug-config delete diff exit/quit experimental feedback hooks ide " +
      "import keymap memories pets/pet plan plugins ps pwd/cwd raw rc/remote setup-default-sandbox statusline " +
      "stop/clean theme title tui vim voice warnings",
  },
  // Pi 1.11.0: this app's own commands have Pi's names.
  pi: { mapped: "", terminal: "bug changelog quit scoped-models tree trust" },
  // OpenCode v2
  opencode: {
    mapped:
      "clear/new sessions/resume/continue models variants/thinking/effort connect/login/auth mcps help rename " +
      "copy export settings status fork undo skills",
    terminal:
      "agents cd debug diff editor exit/quit/q find highlights open/projects/project pair/web plugins redo " +
      "restart terminal themes timeline update worktrees",
  },
  // fx 0.0.20
  fx: {
    mapped:
      "clear/new/reset resume model effort fast/ultrafast permissions allowlist login logout image/img/images " +
      "paste skills copy settings mcp usage stats credits/balance status fork undo help",
    terminal:
      "agents close feedback hook/hooks launch mods provider quit/exit sandbox shell sound statusline theme " +
      "trace trust version workspace",
    unlisted: "compact rename",
  },
  // Kiro CLI 3.11.1
  kiro: {
    mapped:
      "clear sessions model effort usage stats mcp paste copy settings/config permissions rewind/checkpoint help",
    terminal:
      "changelog editor experiment feedback fullscreen guide issue kmux load logdump quit/exit/q reply save " +
      "session-id theme title transcript voice",
  },
  // GitHub Copilot CLI 1.0.128
  copilot: {
    mapped:
      "clear/new/reset resume/continue model/models rename mcp usage permissions settings/config copy login logout " +
      "undo/rewind help",
    terminal:
      "app diff downgrade exit/quit extensions/extension feedback/bug ide restart search/find statusline/footer " +
      "streamer-mode/on-air tasks terminal-setup theme update/upgrade user vim voice workflows",
  },
  // Antigravity 1.6.3
  antigravity: {
    mapped:
      "clear/new resume/switch/conversation rewind/undo model effort/thinking usage/quota credits copy logout help " +
      "config/settings permissions mcp skills rename",
    terminal:
      "agents artifact codesearch/cs/search credentials/creds detach diff exit/quit feedback hooks keybindings " +
      "migrate-agent-settings open projects remote-control statusline tasks theme title voice/record",
  },
  // Muse 1.5.1
  muse: {
    mapped:
      "clear/new resume model/models effort fast rename/name rewind settings/config permissions mcp usage/cost " +
      "status skills copy export login logout help",
    terminal:
      "exit/quit feedback/bug hud/statusline keymap plugins remote-control rules/memory subagents tasks/ts/ps " +
      "theme upgrade vim voice",
  },
};
