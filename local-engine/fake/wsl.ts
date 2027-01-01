/**
 * A stand-in for `wsl.exe` and `reg.exe`. The "Linux system" is a folder: the short scripts of the adapter really run in
 * it, and T3's launch script does not. Its engine is a second fake engine on 127.0.0.1. `wsl.json` says how it acts.
 */
import { spawn, spawnSync } from "node:child_process";
import { appendFileSync, existsSync, readFileSync, writeFileSync } from "node:fs";

export interface FakeWsl {
  readonly remotePort: number;
  readonly credential: string;
  readonly mode: "ok" | "no_install" | "stub" | "unreadable";
}

const [folder, program, ...args] = process.argv.slice(2) as [string, string, ...string[]];
const { mode, remotePort, credential } = JSON.parse(readFileSync(`${folder}/wsl.json`, "utf8")) as FakeWsl;
const home = `${folder}/linux`;
appendFileSync(`${folder}/wsl.log`, `${JSON.stringify({ pid: process.pid, program, args })}\n`);

if (program === "reg") process.exit(mode === "unreadable" || (mode === "stub" && /WSLService|LxssManager/.test(args[1]!)) ? 1 : 0);
if (args[0] === "-l") {
  process.stdout.write(Buffer.from("\ufeff  NAME            STATE           VERSION\r\n* Ubuntu-24.04    Running         2\r\n  Debian          Stopped         2\r\n", "utf16le"));
} else {
  let script = "";
  for await (const part of process.stdin) script += part;
  if (args.at(-1) === "cat") process.exit(0);
  if (script.includes("remotePort")) {
    if (mode === "no_install") {
      process.stderr.write("T3 Code needs curl or wget on the remote host.\n");
      process.exit(1);
    }
    spawnSync("sh", ["-s"], { input: script.split("\n").slice(0, 2).join("\n") + "\n", env: { ...process.env, HOME: home } });
    const state = `${home}/.t3/ssh-launch/${args.at(-1)!}`;
    writeFileSync(`${state}/run-t3.sh`, `#!/bin/sh\n[ "$1 $2 $3" = "auth pairing create" ] && echo '${JSON.stringify({ credential })}'\n`, { mode: 0o755 });
    if (!existsSync(`${state}/managed`)) {
      const server = spawn("/bin/sh", ["-c", "while :; do sleep 1; done", "t3", "serve", "--host", "127.0.0.1", "--port", "1"], { detached: true, stdio: "ignore" });
      server.unref();
      writeFileSync(`${state}/pid`, `${server.pid}\n`);
      writeFileSync(`${state}/managed`, "managed\n");
    }
    process.stdout.write(`${JSON.stringify({ remotePort, serverKind: "managed" })}\n`);
  } else {
    const { stdout, stderr, status } = spawnSync("sh", ["-s"], { input: script, env: { ...process.env, HOME: home, PATH: `${folder}/bin:${process.env["PATH"]}` } });
    process.stdout.write(stdout);
    process.stderr.write(stderr);
    process.exitCode = status ?? 1;
  }
}
