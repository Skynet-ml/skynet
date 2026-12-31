/** Runs a CLI's terminal sign-in in the engine, in the shape of the host sign-in that the terminal view reads. */
import { type EngineSession, openEngineSession } from "@/features/local-engine";
import type { HostLogin, HostLoginOutput } from "../hooks/use-host-cli-providers";
import { antigravitySignIn, engineAccountId, syncEngineAccounts } from "./engine-accounts";
import { ANTIGRAVITY } from "./local-models";

type Step =
  | { readonly type: "terminal"; readonly output: string }
  | { readonly type: "done" }
  | { readonly type: "failed"; readonly message: string }
  | { readonly type: "browser"; readonly url: string }
  | { readonly type: "device_code" | "credentials" | "confirm_plaintext_storage" };

interface Run {
  login: HostLogin;
  output: string;
  session: EngineSession;
  wake: Set<() => void>;
}

const READ_WAIT_MS = 10_000;
// The engine cannot sign in the Cursor CLI that this row runs.
const SKYNET_ONLY = new Set(["acp:cursor"]);
const ERRORS: Readonly<Record<string, string>> = {
  "Cancelled.": "cancelled",
  "The command took too long.": "timed_out",
};

const runs = new Map<string, Run>();

function end(run: Run, change: Pick<HostLogin, "status" | "error" | "detail">): void {
  if (run.login.status !== "running") return;
  run.login = { ...run.login, ...change };
}

function tell(run: Run): void {
  for (const wake of [...run.wake]) wake();
}

/** Whether the engine runs the sign-in `id` (`<provider>` or `<provider>@<account>`). */
export const isEngineSignIn = (id: string): boolean => runs.has(id);

/** Start the sign-in in the engine; null when Skynet's own sign-in must run instead. */
export async function startEngineSignIn(id: string): Promise<HostLogin | null> {
  const at = id.lastIndexOf("@");
  const [provider, account] = at < 0 ? [id, null] : [id.slice(0, at), id.slice(at + 1)];
  dropEngineSignIn(id);
  if (SKYNET_ONLY.has(provider) || !(await syncEngineAccounts())) return null;
  // Chats use the engine's sign-in, and optimization runs use Skynet's: with the first one there, the second follows.
  if (provider === ANTIGRAVITY && (await antigravitySignIn(account)) === true) return null;

  return new Promise((resolve) => {
    let began = false;
    const run: Run = {
      login: {
        provider: id,
        kind: "login",
        status: "running",
        method: null,
        url: null,
        user_code: null,
        // The engine opens the page, once.
        opens_page: true,
        exit_code: null,
        error: null,
        detail: null,
      },
      output: "",
      wake: new Set(),
      session: openEngineSession<Step>("providers", "signIn", [engineAccountId(provider, account)], (event) => {
        if (!began) {
          began = true;
          // Nothing ran yet, so Skynet's own sign-in can still take over.
          if (event.type === "end") return resolve(null);
          runs.set(id, run);
        }
        if (event.type === "end") {
          end(run, { status: "failed", error: "sign_in_failed", detail: event.error?.message ?? null });
        } else if (event.value.type === "terminal") run.output += event.value.output;
        else if (event.value.type === "browser") run.login = { ...run.login, url: event.value.url, needs_consent: true };
        else if (event.value.type === "done") end(run, { status: "done", error: null });
        else if (event.value.type === "failed") {
          const { message } = event.value;
          end(run, { status: "failed", error: ERRORS[message] ?? "sign_in_failed", detail: message });
        }
        resolve(run.login);
        tell(run);
      }),
    };
  });
}

/** Read the terminal text after `since`; waits a while for new text. */
export async function readEngineSignIn(id: string, since: number): Promise<HostLoginOutput> {
  const run = runs.get(id)!;
  if (run.output.length <= since && run.login.status === "running") {
    await new Promise<void>((resolve) => {
      const wake = () => {
        clearTimeout(timer);
        run.wake.delete(wake);
        resolve();
      };
      const timer = setTimeout(wake, READ_WAIT_MS);
      run.wake.add(wake);
    });
  }
  return { ...run.login, data: run.output.slice(since), offset: run.output.length };
}

/** Send keys to the terminal. */
export async function sendEngineSignIn(id: string, data: string): Promise<HostLogin> {
  const run = runs.get(id)!;
  await run.session.reply({ terminal: data });
  return run.login;
}

/** Tell the agent that the user opens its sign-in page. */
export async function agreeEngineSignIn(id: string): Promise<HostLogin> {
  const run = runs.get(id)!;
  await run.session.reply({ confirm: true });
  run.login = { ...run.login, needs_consent: false };
  return run.login;
}

/** The state of the sign-in. The engine's terminal has a fixed size, so a resize only reads this. */
export const engineSignInState = (id: string): HostLogin => runs.get(id)!.login;

/** Stop the sign-in. */
export async function cancelEngineSignIn(id: string): Promise<void> {
  const run = runs.get(id)!;
  if (run.login.status !== "running") return;
  end(run, { status: "failed", error: "cancelled", detail: null });
  tell(run);
  await run.session.cancel().catch(() => {});
  run.session.detach();
}

function dropEngineSignIn(id: string): void {
  if (!runs.has(id)) return;
  void cancelEngineSignIn(id);
  runs.delete(id);
}
