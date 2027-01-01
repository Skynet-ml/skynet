/**
 * A stand-in for the `ssh` program. It never opens a network connection to another computer: the "other computer" is a
 * second fake engine on 127.0.0.1. `ssh.json` beside the starter says how it acts, and `ssh.log` keeps its arguments.
 */
import { appendFileSync, readFileSync } from "node:fs";
import { connect, createServer } from "node:net";

export interface FakeSsh {
  readonly remotePort: number;
  readonly credential: string;
  readonly mode: "ok" | "password" | "host_key" | "host_key_changed" | "down" | "no_install";
  readonly password?: string;
}

const folder = process.argv[2]!;
const args = process.argv.slice(3);
const { mode, password, remotePort, credential } = JSON.parse(readFileSync(`${folder}/ssh.json`, "utf8")) as FakeSsh;
const forward = args.includes("-N") ? args[args.indexOf("-L") + 1]! : null;
const host = args.includes("--") ? args[args.indexOf("--") + 1]! : args.at(-1)!;
const command = args.slice(args.indexOf(host) + 1).join(" ");
appendFileSync(`${folder}/ssh.log`, `${JSON.stringify({ pid: process.pid, forward: forward !== null, args: args.map((arg) => arg.slice(0, 200)) })}\n`);

function fail(text: string): never {
  process.stderr.write(`${text}\n`);
  process.exit(255);
}

if (args.includes("-G")) {
  process.stdout.write(`hostname 192.0.2.7\nuser tester\nport 22\n`);
  process.exit(0);
}
if (mode === "down") fail(`ssh: connect to host ${host} port 22: Connection refused`);
if (mode === "host_key") fail("Host key verification failed.");
if (mode === "host_key_changed") fail("@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @\nHost key verification failed.");
if (mode === "password" && process.env["T3_SSH_AUTH_SECRET"] !== password) fail("Permission denied (publickey,password).");

if (forward) {
  const [localPort, target, port] = forward.split(":") as [string, string, string];
  createServer((near) => {
    const far = connect(Number(port), target);
    near.once("data", (first) => {
      // T3 waits for the web page of the other server. A release has one, and the engine of the tests has none.
      if (first.toString().startsWith("GET / HTTP")) return void near.end("HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
      far.write(first);
      near.pipe(far).pipe(near);
    });
    near.on("error", () => far.destroy());
    far.on("error", () => near.destroy());
  }).listen(Number(localPort), "127.0.0.1");
} else {
  let script = "";
  for await (const part of process.stdin) script += part;
  if (command.trim() === "sh -s") process.exit(0);
  if (mode === "no_install") fail("T3 Code needs curl or wget on the remote host.");
  process.stdout.write(script.includes("remotePort") ? `${JSON.stringify({ remotePort, serverKind: "managed" })}\n` : `${JSON.stringify({ credential })}\n`);
}
