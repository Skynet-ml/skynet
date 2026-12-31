/**
 * A fake vendor CLI. Its sign-in and usage are in `<folder>/state.json`; the folder is `$FAKE_CLI_HOME`, or
 * `$CODEX_HOME`. `login` (or `/login`, typed) asks for a code, `logout` ends the sign-in, `app-server` speaks enough of Codex's protocol
 * for T3 to read the account, the models and the limits. A chat turn ends with a usage limit error, or with an answer
 * for a folder with `answers: true`. A `feedback/upload` only goes to `uploads.log` in the folder.
 */
import { appendFileSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { createInterface } from "node:readline";

const folder = process.env["FAKE_CLI_HOME"] ?? process.env["CODEX_HOME"]!;
const file = join(folder, "state.json");
const read = (): { email?: string; used?: number; credits?: number; answers?: boolean } => {
  try {
    return JSON.parse(readFileSync(file, "utf8"));
  } catch {
    return {};
  }
};
const write = (state: object) => {
  mkdirSync(folder, { recursive: true });
  writeFileSync(file, JSON.stringify(state));
};
const args = process.argv.slice(2);
const version = process.env["FAKE_VERSION"] ?? "0.159.0";
const lines = createInterface({ input: process.stdin });

function login(): void {
  const env = Object.fromEntries(Object.entries(process.env).filter(([name]) => /^(GEMINI|AGY|SSH_CONN|KIRO_|MUSE_)/.test(name)));
  write({ ...read(), args, env });
  const ask = () => {
    process.stdout.write("Open https://example.invalid/login\r\nCode: ");
    lines.once("line", (code) => {
      if (code.trim() !== "good") process.exit(3);
      write({ ...read(), email: "new@example.invalid" });
      process.exit(0);
    });
  };
  if (!process.env["FAKE_ENTER"]) return ask();
  process.stdout.write("Press Enter to open your browser\r\n");
  lines.once("line", () => {
    appendFileSync(join(folder, "browser.log"), "opened\n");
    ask();
  });
}

if (args.includes("--version")) {
  console.log(`codex-cli ${version}`);
  process.exit(0);
} else if (args.length === 0) {
  lines.once("line", (typed) => (typed.trim() === "/login" ? login() : process.exit(4)));
} else if (args.at(-1) === "login" || args.includes("--login") || args.at(-1) === "--use-device-flow") {
  login();
} else if (args.at(-1) === "logout") {
  write({});
  process.exit(Number(process.env["FAKE_LOGOUT_CODE"] ?? 0));
} else if (args[0] === "app-server") {
  const send = (message: object) => process.stdout.write(`${JSON.stringify(message)}\n`);
  const limits = (used: number) => ({
    limitId: "codex", planType: "plus",
    primary: { usedPercent: used, resetsAt: 4_000_000_000, windowDurationMins: 300 },
    secondary: { usedPercent: 5, resetsAt: 4_000_000_000, windowDurationMins: 10_080 },
  });
  lines.on("line", (line) => {
    const { id, method, params } = JSON.parse(line);
    if (id === undefined || method === undefined) return;
    const { email, used = 0, credits = 0, answers: working } = read();
    const turn = (status: string) => ({ id: "native-turn", items: [], status });
    const answers: Record<string, () => object> = {
      initialize: () => ({ userAgent: `codex_cli_rs/${version} (fake)`, codexHome: folder, platformFamily: "unix", platformOs: "macos" }),
      "account/read": () => ({ account: email ? { type: "chatgpt", email, planType: "plus" } : null, requiresOpenaiAuth: true }),
      "account/logout": () => (write({ used }), {}),
      "skills/list": () => ({ data: [] }),
      "config/read": () => ({ config: {}, origins: {} }),
      "account/rateLimits/read": () => ({ rateLimits: limits(used), rateLimitsByLimitId: { codex: limits(used) }, rateLimitResetCredits: { availableCount: credits } }),
      "account/rateLimitResetCredit/consume": () => {
        if (credits === 0) return { outcome: "noCredit" };
        write({ ...read(), used: 0, credits: credits - 1 });
        return { outcome: "reset" };
      },
      "model/list": () => ({
        data: [{ id: "fake-model", model: "fake-model", displayName: "Fake model", description: "", hidden: false, isDefault: true,
          supportedReasoningEfforts: [{ reasoningEffort: "low", description: "" }], defaultReasoningEffort: "low" }],
        nextCursor: null,
      }),
    };
    if (working) {
      answers["thread/start"] = () => ({
        approvalPolicy: "never", approvalsReviewer: "user", cwd: params.cwd ?? folder, model: "fake-model", modelProvider: "fake", sandbox: { type: "dangerFullAccess" },
        thread: { id: "native-thread", sessionId: "native-thread", cliVersion: version, createdAt: 1, updatedAt: 1, cwd: params.cwd ?? folder, ephemeral: false, modelProvider: "fake", preview: "", projectId: null, source: "appServer", status: { type: "idle" }, turns: [] },
      });
      answers["turn/start"] = () => ({ turn: turn("inProgress") });
      answers["feedback/upload"] = () => (appendFileSync(join(folder, "uploads.log"), `${JSON.stringify(params)}\n`), { threadId: "feedback-1" });
    }
    if (answers[method]) send({ id, result: answers[method]() });
    else if (method === "thread/start") send({ id, error: { code: -32000, message: `You've hit your usage limit (${email}).` } });
    else send({ id, error: { code: -32601, message: `no ${method}` } });
    if (working && method === "turn/start") {
      send({ method: "turn/started", params: { threadId: "native-thread", turn: turn("inProgress") } });
      send({ method: "turn/completed", params: { threadId: "native-thread", turn: turn("completed") } });
    }
  });
} else process.exit(1);
