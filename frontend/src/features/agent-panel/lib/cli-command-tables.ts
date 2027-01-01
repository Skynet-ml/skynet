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
  | "rewind"
  | "plan"
  | "changes"
  | "background"
  | "terminal"
  | "theme"
  | "sound"
  | "providers"
  | "voice"
  | "folder"
  | "hooks"
  | "stop_terminals"
  | "delete";

/** What a command name does in this app, unless the table of its CLI says something else in `controls`. */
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
  plan: "plan",
  diff: "changes",
  tasks: "background",
  agents: "background",
  subagents: "background",
  workflows: "background",
  ps: "background",
  stop: "background",
  terminal: "terminal",
  theme: "theme",
  themes: "theme",
  sound: "sound",
  update: "providers",
  user: "providers",
  voice: "voice",
  keybindings: "hotkeys",
  keymap: "hotkeys",
  pwd: "folder",
  hooks: "hooks",
  delete: "delete",
  load: "resume",
  save: "export",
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
  "fork",
  "plan",
]);

export interface CliCommandTable {
  /** Commands with a control here, as "name/alias". */
  mapped: string;
  /** The controls of names that mean something else in this CLI than in `CLI_CONTROLS`. */
  controls?: Readonly<Record<string, CliControl>>;
  /** Commands that only the CLI's own terminal can run, as "name/alias". */
  terminal: string;
  /** Commands that a CLI can also run elsewhere, but that this app has no control for, as "name/alias". */
  noControl?: string;
  /** Commands that the CLI runs from a message but does not list. */
  unlisted?: string;
}

export const CLI_COMMAND_TABLES: Readonly<Record<string, CliCommandTable>> = {
  // Claude Code 2.1.358
  "claude-code": {
    mapped:
      "clear/reset/new resume/continue rewind/checkpoint/undo model effort fast rename config/settings " +
      "usage/cost/stats status mcp copy export help login logout permissions/allowed-tools diff " +
      "keybindings stop theme update voice workflows tasks/bashes plan",
    terminal:
      "artifacts background/bg buddy bug/share chrome desktop/app exit/quit feedback focus heapdump hooks " +
      "ide install-github-app install-slack-app memory mobile/ios/android passes powerup privacy-settings " +
      "radio rate-limit-options remote-control/rc remote-env restart sandbox scroll-speed setup-bedrock " +
      "setup-vertex statusline stickers teleport/tp terminal-setup tui upgrade usage-credits web-setup",
  },
  // Codex 0.180.0
  "codex-cli": {
    mapped:
      "clear/new resume fork model config permissions rename status usage mcp copy export mention skills " +
      "logout agents delete diff hooks keymap plan ps pwd/cwd stop/clean theme voice",
    controls: { stop: "stop_terminals" },
    terminal:
      "app daemon exit/quit ide pets/pet raw setup-default-sandbox statusline title tui vim warnings",
    noControl:
      "approve apps archive debug-config experimental feedback import memories plugins rc/remote",
  },
  // Pi 1.11.0: this app's own commands have Pi's names.
  pi: { mapped: "", terminal: "bug changelog quit scoped-models tree trust" },
  // OpenCode v2
  opencode: {
    mapped:
      "clear/new sessions/resume/continue models variants/thinking/effort connect/login/auth mcps help " +
      "rename copy export settings status fork undo skills diff terminal themes update",
    terminal:
      "cd debug editor exit/quit/q find highlights open/projects/project pair/web plugins restart " +
      "timeline worktrees",
    noControl: "agents redo",
  },
  // fx 0.0.20
  fx: {
    mapped:
      "clear/new/reset resume model effort fast/ultrafast permissions allowlist login logout " +
      "image/img/images paste skills copy settings mcp usage credits/balance status fork help agents " +
      "sound theme",
    terminal:
      "close feedback hook/hooks launch mods provider quit/exit sandbox shell statusline trace trust " +
      "stats",
    unlisted: "compact rename",
    noControl: "version workspace undo",
  },
  // Kiro CLI 3.11.1
  kiro: {
    mapped:
      "clear sessions model effort usage stats mcp paste copy settings/config permissions " +
      "rewind/checkpoint help load save theme voice plan",
    terminal:
      "changelog editor experiment feedback fullscreen guide issue kmux logdump quit/exit/q reply title " +
      "transcript",
    noControl: "session-id",
  },
  // GitHub Copilot CLI 1.0.128
  copilot: {
    mapped:
      "clear/new/reset resume/continue model/models rename mcp usage permissions settings/config copy " +
      "login logout undo/rewind help diff tasks theme update/upgrade user voice workflows plan",
    terminal:
      "app downgrade exit/quit extensions/extension feedback/bug ide restart search/find " +
      "statusline/footer streamer-mode/on-air terminal-setup vim",
  },
  // Antigravity 1.6.3
  antigravity: {
    mapped:
      "clear/new resume/switch/conversation rewind/undo model effort/thinking usage/quota credits copy " +
      "logout help config/settings permissions mcp skills rename agents diff keybindings tasks theme " +
      "voice/record plan",
    terminal:
      "artifact codesearch/cs/search credentials/creds detach exit/quit feedback hooks " +
      "migrate-agent-settings open projects remote-control statusline title",
  },
  // Muse 1.5.1
  muse: {
    mapped:
      "clear/new resume model/models effort fast rename/name rewind settings/config permissions mcp " +
      "usage/cost status skills copy export login logout help keymap subagents tasks/ts/ps theme voice",
    terminal:
      "exit/quit feedback/bug hud/statusline plugins remote-control rules/memory upgrade vim",
  },
};
