import { spawn } from "node:child_process";
import os from "node:os";
import { isLinux, isWindows, type Platform } from "./platform";
import { withoutAppImage } from "./platform/linux";
import { cliFolders } from "./platform/paths";
import { inheritedName, windowsPath } from "./platform/shell-env";
import { SECRET_ENV_KEYS } from "./secrets";

/**
 * The only variables a child inherits from the app's environment (§1.7). Every
 * other variable is dropped, so no provider key, base URL, profile, federation
 * id or config switch reaches claude, codex or the stack. The
 * stack gets its settings (APP_*, ports) as explicit overrides from index.ts,
 * never from the user's shell. Its secrets are in a file (writeStackSecrets).
 * The DOCKER_* keys select the Docker daemon (Colima, remote contexts); they
 * carry no provider credential. The names from SSH_AUTH_SOCK on are the ones
 * that backend/core/local/login_env.py reads from the login shell, so that git,
 * Java and Android commands work. __MISE_DIFF stays out: it can hold the values
 * of other variables.
 */
export const ALLOWED_ENV_KEYS = [
  "PATH",
  "HOME",
  "USER",
  "LOGNAME",
  "SHELL",
  "TMPDIR",
  "LANG",
  "TERM",
  "TZ",
  "CLAUDE_CONFIG_DIR",
  "CODEX_HOME",
  "HTTP_PROXY",
  "HTTPS_PROXY",
  "ALL_PROXY",
  "NO_PROXY",
  "http_proxy",
  "https_proxy",
  "all_proxy",
  "no_proxy",
  "SSL_CERT_FILE",
  "SSL_CERT_DIR",
  "NODE_EXTRA_CA_CERTS",
  "CODEX_CA_CERTIFICATE",
  "DOCKER_HOST",
  "DOCKER_CONTEXT",
  "DOCKER_CONFIG",
  "DOCKER_CERT_PATH",
  "DOCKER_TLS_VERIFY",
  "SSH_AUTH_SOCK",
  "JAVA_HOME",
  "ANDROID_HOME",
  "ANDROID_SDK_ROOT",
  "PNPM_HOME",
  "HOMEBREW_PREFIX",
  "HOMEBREW_CELLAR",
  "HOMEBREW_REPOSITORY",
  "DBUS_SESSION_BUS_ADDRESS",
  "DISPLAY",
  "WAYLAND_DISPLAY",
  "AZURE_CONFIG_DIR",
  "GH_CONFIG_DIR",
  "GLAB_CONFIG_DIR",
  "DO_NOT_TRACK",
] as const;

/** Every variable with one of these prefixes is inherited too (locale and XDG directories). */
export const ALLOWED_ENV_PREFIXES = ["LC_", "XDG_"] as const;

const LOGIN_SHELL_TIMEOUT_MS = 10_000;

/** The PATH used when the login shell cannot be read. */
export function fallbackPath(home: string = os.homedir(), platform?: Platform): string {
  if (isLinux(platform)) return [...cliFolders(home, {}, platform), "/usr/bin", "/bin"].join(":");
  return ["/opt/homebrew/bin", "/usr/local/bin", `${home}/.local/bin`, "/usr/bin", "/bin"].join(":");
}

/** Parse the output of `env -0` (NUL-separated KEY=VALUE records). */
export function parseEnvNul(output: string): Record<string, string> {
  const env: Record<string, string> = {};
  for (const record of output.split("\0")) {
    const eq = record.indexOf("=");
    if (eq <= 0) continue;
    // A login shell can print a banner before `env -0` runs; only the text
    // after the last newline of the first record belongs to the variable name.
    const rawKey = record.slice(0, eq);
    const key = rawKey.slice(rawKey.lastIndexOf("\n") + 1);
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(key)) continue;
    env[key] = record.slice(eq + 1);
  }
  return env;
}

export type ExecFileLike = (
  file: string,
  args: string[],
  options: { timeout: number; env: NodeJS.ProcessEnv },
) => Promise<{ stdout: string }>;

const defaultExec: ExecFileLike = (file, args, options) =>
  new Promise((resolve, reject) => {
    // Its own process group keeps an interactive shell off any terminal, and lets
    // the timeout kill what the rc files started. It ignores SIGTERM, so SIGKILL;
    // stdin is /dev/null, so an rc file that reads it gets EOF.
    const child = spawn(file, args, { env: options.env, detached: true, stdio: ["ignore", "pipe", "ignore"] });
    let stdout = "";
    child.stdout.setEncoding("utf8");
    child.stdout.on("data", (chunk: string) => {
      stdout += chunk;
    });
    const killGroup = () => {
      try {
        process.kill(-child.pid!, "SIGKILL");
      } catch {
        // Already gone.
      }
    };
    const timer = setTimeout(() => {
      killGroup();
      child.stdout.destroy();
      reject(new Error("login shell timed out"));
    }, options.timeout);
    child.on("error", (err) => {
      clearTimeout(timer);
      reject(err);
    });
    const settle = (code: number | null) => {
      clearTimeout(timer);
      if (code === 0) resolve({ stdout });
      else reject(new Error(`login shell exited with ${code}`));
    };
    // A job the rc files put in the background can hold stdout open after the
    // shell exits, so "close" can come late. The output is in after a short grace.
    // With the shell gone, the group holds only those jobs; each check would
    // otherwise leave one more copy running after the app quits. They get the
    // shell's own time budget first, so rc upkeep (zcompile under a lock) ends cleanly.
    child.on("exit", (code) => {
      setTimeout(killGroup, options.timeout).unref();
      if (code !== 0) return;
      setTimeout(() => {
        child.stdout.destroy();
        settle(code);
      }, 100);
    });
    child.on("close", settle);
  });

/**
 * Read PATH from the user's login shell. Apps opened from Finder inherit a
 * minimal launchd PATH that misses Homebrew, nvm and ~/.local/bin, which is
 * where docker, codex and claude usually live. Windows gives an app the full PATH.
 */
export async function loginShellPath(
  opts: { shell?: string; home?: string; exec?: ExecFileLike; timeoutMs?: number; platform?: Platform } = {},
): Promise<{ path: string; fromShell: boolean }> {
  if (isWindows(opts.platform)) return { path: windowsPath(process.env, opts.home), fromShell: false };
  const shell = opts.shell || process.env.SHELL || (isLinux(opts.platform) ? "/bin/bash" : "/bin/zsh");
  const home = opts.home || os.homedir();
  const exec = opts.exec ?? defaultExec;
  // nvm refuses to load when npm_config_prefix is set, and `npm run dev` sets
  // it. The shell then finds another, maybe too old, node.
  const base = Object.fromEntries(Object.entries(withoutAppImage(process.env)).filter(([key]) => !key.toLowerCase().startsWith("npm_")));
  // Interactive first: zsh reads .zshrc only in interactive shells, and nvm's
  // installer puts its PATH lines there. A .zshrc that execs tmux or another
  // shell prints no env, so a plain login shell is the next try.
  for (const flags of ["-ilc", "-lc"]) {
    try {
      const { stdout } = await exec(shell, [flags, "env -0"], {
        timeout: opts.timeoutMs ?? LOGIN_SHELL_TIMEOUT_MS,
        env: { ...base, HOME: home, SHELL: shell, TERM: "dumb" },
      });
      const parsed = parseEnvNul(stdout).PATH;
      if (parsed && parsed.trim()) return { path: parsed, fromShell: true };
    } catch {
      // Timeout, missing shell or a broken rc file: the fallback PATH still finds Homebrew installs.
    }
  }
  return { path: fallbackPath(home, opts.platform), fromShell: false };
}

/**
 * Build a child process environment: only the allowed variables of the base
 * env, plus explicit overrides. CLI checks pass only PATH; the stack passes its
 * own settings. ELECTRON_RUN_AS_NODE is not allowed, so a stray inherited copy
 * (it turns every spawned Electron binary into plain Node) is dropped, while an
 * explicit override still sets it for the bundled web server. A secret
 * override throws: the stack reads its secrets from the file that
 * APP_SECRETS_FILE names (SKY-1182). On Windows the child also inherits
 * WINDOWS_ENV_KEYS, and names match in any case.
 */
export function buildChildEnv(
  base: NodeJS.ProcessEnv,
  overrides: Record<string, string | undefined> = {},
  platform?: Platform,
): Record<string, string> {
  const env: Record<string, string> = {};
  for (const [key, value] of Object.entries(withoutAppImage(base))) {
    const name = inheritedName(key, ALLOWED_ENV_KEYS, ALLOWED_ENV_PREFIXES, platform);
    if (value !== undefined && name) env[name] = value;
  }
  for (const [key, value] of Object.entries(overrides)) {
    if ((SECRET_ENV_KEYS as readonly string[]).includes(key)) throw new Error(`${key} goes in the secrets file, not in the environment`);
    if (value === undefined) delete env[key];
    else env[key] = value;
  }
  return env;
}

/** Name a dotenv file that the backend or `next dev` loads: `.env` or `.env.*`, except `.env.example`. */
export function isLoadedEnvFile(name: string): boolean {
  return name === ".env" || (name.startsWith(".env.") && name !== ".env.example");
}
