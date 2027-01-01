/**
 * The coding-agent CLIs the Mac app knows, and the pure helpers of the
 * proposer's subscription field. It lives in `shared/` so pure submit helpers
 * can read a pick without loading the local-runtime feature barrel, which
 * pulls in React hooks.
 */
export type CliProvider = "codex" | "claude" | "antigravity";

/** A CLI in the plan-use report. Factory Droid signs in through its terminal, so it has no app-run setup. */
export type UsageCli = CliProvider | "droid";

/** A CLI whose subscription a Mac app run can use in its boxes (SKY-1217, SKY-1218). */
export type SubscriptionCli = "antigravity" | "claude" | "codex";

/** Every CLI subscription a run can use; the backend's `subscription_cli` values. */
export const SUBSCRIPTION_CLIS: readonly SubscriptionCli[] = ["antigravity", "claude", "codex"];

// Radix Select needs one string per item, so a subscription item in the
// subscription menu carries this prefix.
const SUBSCRIPTION_PICK_PREFIX = "subscription:";

// Radix Select cannot hold an empty value, so "no subscription" has its own.
export const SUBSCRIPTION_OFF = "off";

// The Mac's own agent CLIs that the local backend can chat through
// (SKY-1293): a model id is `<provider id>/<model>`. Brand names stay as is.
// The backend also lists each public ACP registry agent as `acp:<id>`; those
// are not known ahead, so their label comes from the backend's row.
export const HOST_CLI_PROVIDERS: Readonly<Record<string, string>> = {
  "claude-code": "Claude Code",
  "codex-cli": "Codex",
  antigravity: "Antigravity",
  kiro: "Kiro",
  copilot: "GitHub Copilot",
  opencode: "OpenCode",
  pi: "Pi",
  muse: "Muse",
  fx: "fx",
  cursor: "Cursor",
};

// Older drafts and runs name three CLIs by a short id.
const OLD_CLI_IDS: Readonly<Record<string, string>> = {
  claude: "claude-code",
  codex: "codex-cli",
  opencode_v2: "opencode",
};

/** The CLI list's id for a stored CLI id. */
export function runCliId(cli: string): string {
  return OLD_CLI_IDS[cli] ?? cli;
}

// The names from the backend's last model list: CLI id to CLI name, and model id to model name.
const listedCliNames = new Map<string, string>();
const listedCliModels = new Map<string, string>();

/** Keep the names of the listed CLI models, so every surface can name a CLI and its model. */
export function noteCliModels(
  rows: ReadonlyArray<{ value: string; label: string; provider_label?: string | null }>,
): void {
  for (const { value, label, provider_label } of rows) {
    listedCliModels.set(value, label);
    if (provider_label) listedCliNames.set(value.split("/", 1)[0]!, provider_label);
  }
}

/** The name of a CLI. An ACP agent that no list names yet gets a name from its id, never the raw id. */
export function runCliLabel(cli: string): string {
  const id = runCliId(cli);
  const known = HOST_CLI_PROVIDERS[id] ?? listedCliNames.get(id);
  if (known) return known;
  if (!id.startsWith("acp:")) return id;
  // The Cursor agent signs in as Grok Build.
  if (id === "acp:cursor") return "Grok Build";
  return id
    .slice("acp:".length)
    .split("-")
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(" ");
}

/** A CLI model's own name. `shown` can end in the CLI's name, which the caller shows apart. */
export function cliModelName(model: string, shown: string): string {
  const listed = listedCliModels.get(model);
  if (listed) return listed;
  const suffix = ` · ${runCliLabel(model.split("/", 1)[0]!)}`;
  return shown.endsWith(suffix) ? shown.slice(0, -suffix.length) : shown;
}

/** The subscription menu value of a subscription item. */
export function subscriptionPick(cli: SubscriptionCli): string {
  return `${SUBSCRIPTION_PICK_PREFIX}${cli}`;
}

/** The subscription a subscription menu value or a model name names, or null for none. */
export function subscriptionFromPick(value: string | null | undefined): SubscriptionCli | null {
  const cli = value?.startsWith(SUBSCRIPTION_PICK_PREFIX)
    ? value.slice(SUBSCRIPTION_PICK_PREFIX.length)
    : null;
  return SUBSCRIPTION_CLIS.find((known) => known === cli) ?? null;
}

/** The host CLI provider id of a `<provider id>/<model>` id, else null. */
export function hostCliProvider(model: string | null | undefined): string | null {
  const slash = model?.indexOf("/") ?? -1;
  if (!model || slash < 1 || slash === model.length - 1) return null;
  const id = model.slice(0, slash);
  return Object.hasOwn(HOST_CLI_PROVIDERS, id) || /^acp:./.test(id) ? id : null;
}

/** Whether `model` is a `<provider id>/<model>` id that one of the Mac's own CLIs runs. */
export function isHostCliModelId(model: string | null | undefined): boolean {
  return hostCliProvider(model) !== null;
}
