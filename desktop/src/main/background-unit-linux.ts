import { execFile } from "node:child_process";
import path from "node:path";

const TIMEOUT_MS = 15_000;

// systemd replaces `%h` and the like in every value.
const escapeSpecifiers = (text: string): string => text.replaceAll("%", "%%");
const quote = (text: string): string => (/\s/.test(text) ? `"${escapeSpecifiers(text)}"` : escapeSpecifiers(text));

/** systemd refuses a program with a quote, a backslash or a control character in its path, also between quotes. */
export const unitCanStart = (execPath: string): boolean => !/[\u0000-\u001f\u007f"'\\]/.test(execPath);

/**
 * The systemd user unit that starts this app hidden at login.
 *
 * T3 Code's own unit starts a server without a screen at `default.target`. This
 * is the app, which cannot start without a display, so it waits for the session.
 */
export function loginUnit(job: { execPath: string; flag: string; name: string; logPath: string }): string {
  return [
    "[Unit]",
    `Description=${escapeSpecifiers(job.name)} (background)`,
    "After=graphical-session.target",
    "PartOf=graphical-session.target",
    "StartLimitIntervalSec=300",
    "StartLimitBurst=5",
    "",
    "[Service]",
    "Type=simple",
    "WorkingDirectory=%h",
    `ExecStart=${quote(job.execPath)} ${job.flag}`,
    // The app stops its own database and engine. systemd ends what is left after the time limit.
    "KillMode=mixed",
    "TimeoutStopSec=90",
    // A helper that runs out of memory must not stop the app.
    "OOMPolicy=continue",
    // An exit with 0 is an update, a real quit, or a second copy that found the first.
    "Restart=on-failure",
    "RestartSec=10",
    `StandardOutput=append:${escapeSpecifiers(job.logPath)}`,
    `StandardError=append:${escapeSpecifiers(job.logPath)}`,
    "",
    "[Install]",
    "WantedBy=graphical-session.target",
    "",
  ].join("\n");
}

/** The program that a unit of `loginUnit` starts, or null for another text. */
export function unitProgram(unit: string): string | null {
  const line = /^ExecStart=(?:"([^"]+)"|(\S+)) /m.exec(unit);
  return line && (line[1] ?? line[2]).replaceAll("%%", "%");
}

/** Whether systemd runs this copy as its service: `cgroup` is /proc/self/cgroup. */
export function runsInOwnUnit(cgroup: string, appId: string): boolean {
  return cgroup.split("\n").some((line) => {
    const unit = line.slice(line.lastIndexOf("/") + 1);
    return unit === `${appId}.background.service` || (unit.startsWith(`${appId}.relaunch-`) && unit.endsWith(".service"));
  });
}

/**
 * The arguments of `systemd-run` that start the app again after this copy ends.
 *
 * When the main program of a service ends, systemd kills all that it started.
 * That includes Electron's own relaunch helper, which waits for this end. T3
 * Code also uses a transient unit to get out of its service.
 */
export function afterExitArgs(next: { appId: string; pid: number; program: string; args: string[] }): string[] {
  const command = ["/bin/sh", "-c", 'while kill -0 "$1" 2>/dev/null; do sleep 0.2; done; shift; exec "$@"', "sh", String(next.pid), next.program, ...next.args];
  return [
    "--user",
    "--collect",
    "--quiet",
    `--unit=${next.appId}.relaunch-${next.pid}`,
    // The default is the full command, and systemd writes it to the journal. An argument can be a link with the text of the user.
    `--description=Open ${next.appId} again`,
    // As in loginUnit: the app stops its own database and engine.
    "--property=KillMode=mixed",
    "--property=TimeoutStopSec=90",
    "--property=OOMPolicy=continue",
    // systemd puts variables in the arguments.
    ...command.map((arg) => arg.replaceAll("$", () => "$$")),
  ];
}

function systemctl(...args: string[]): Promise<{ ok: boolean; text: string }> {
  return new Promise((resolve) => {
    execFile("systemctl", ["--user", ...args], { timeout: TIMEOUT_MS }, (err, stdout, stderr) =>
      resolve({ ok: !err, text: (stdout || stderr || err?.message || "").trim() }),
    );
  });
}

/** Whether systemd starts the unit at the next login. */
export async function unitWorks(file: string): Promise<boolean> {
  return (await systemctl("is-enabled", path.basename(file))).text === "enabled";
}

/** Let systemd read the unit, and start it at each login. It does not start now: that is a second copy of this app. */
export async function enableUnit(file: string): Promise<void> {
  for (const args of [["daemon-reload"], ["enable", path.basename(file)]]) {
    const answer = await systemctl(...args);
    if (!answer.ok) throw new Error(`systemctl ${args[0]}: ${answer.text}`);
  }
}

/** Take the unit out of the login. A copy that runs goes on, because it can be the app that asks. */
export async function disableUnit(file: string): Promise<void> {
  const answer = await systemctl("disable", path.basename(file));
  if (!answer.ok && (await unitWorks(file))) throw new Error(`systemctl disable: ${answer.text}`);
}

/** Let systemd forget a unit whose file is gone. */
export async function forgetUnit(): Promise<void> {
  await systemctl("daemon-reload");
}
