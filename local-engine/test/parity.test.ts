import assert from "node:assert/strict";
import { constants, cpSync, existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { basename, join } from "node:path";
import { test } from "node:test";
import { accept } from "../parity/accept.ts";
import { compare, DECISIONS_FILE, describe, listProblems, readJson, SURFACE_FILE, type Decisions } from "../parity/check.ts";
import { GAPS_FILE, render } from "../parity/gaps.ts";
import { PIN_DIR, readSurface, type Surface } from "../parity/surface.ts";
// Type only, so that the typecheck covers the file. It runs as a child process.
import type {} from "../parity/read-surface.ts";

const accepted = readJson<Surface>(SURFACE_FILE);
const decisions = readJson<Decisions>(DECISIONS_FILE);
const changesOf = (current: Surface) => compare(accepted, current).map(({ kind, id }) => `${kind} ${id}`);

test("the pinned T3 is the same as the accepted list", () => {
  const current = readSurface(PIN_DIR);
  assert.deepEqual(changesOf(current), []);
  assert.deepEqual(listProblems(current, decisions), []);
});

test("docs/PARITY_GAPS.md is current", () => {
  assert.equal(readFileSync(GAPS_FILE, "utf8"), render(decisions), "Run: node parity/gaps.ts");
});

/** The source of the pin without its packages, which `read-surface.ts` takes from the pin. */
function copyOfPin(): string {
  const root = mkdtempSync(join(tmpdir(), "parity-"));
  const skipped = /^(\.|node_modules$|dist$)/;
  cpSync(PIN_DIR, root, { recursive: true, verbatimSymlinks: true, mode: constants.COPYFILE_FICLONE, filter: (path) => path === PIN_DIR || !skipped.test(basename(path)) });
  return root;
}

function edit(file: string, from: string, to: string): void {
  const text = readFileSync(file, "utf8");
  assert.ok(text.includes(from), `${file} has no ${from}`);
  writeFileSync(file, text.replace(from, to));
}

test("an invented method, item kind, field and capability in T3's source fail the check", (t) => {
  const root = copyOfPin();
  t.after(() => rmSync(root, { recursive: true, force: true }));
  assert.deepEqual(changesOf(readSurface(root)), [], "the copy reads like the pin");

  const contracts = join(root, "packages/contracts/src");
  edit(join(contracts, "rpc.ts"), 'guestShareList: "guestShare.list",', 'guestShareList: "guestShare.list",\n  inventedMethod: "invented.method",');
  edit(join(contracts, "rpc.ts"), "const WsGuestShareListRpc = ", "const WsInventedRpc = Rpc.make(WS_METHODS.inventedMethod, { payload: Schema.Struct({ a: Schema.String }) });\nconst WsGuestShareListRpc = ");
  edit(join(contracts, "rpc.ts"), "\n  WsGuestShareListRpc,", "\n  WsInventedRpc,\n  WsGuestShareListRpc,");
  edit(
    join(contracts, "orchestrationV2.ts"),
    'Schema.Struct({\n      ...base,\n      type: Schema.Literal("run_interrupt_request"),',
    'Schema.Struct({ ...base, type: Schema.Literal("invented_item") }),\n    Schema.Struct({\n      ...base,\n      type: Schema.Literal("run_interrupt_request"),\n      inventedField: Schema.String,',
  );
  edit(join(root, "packages/provider-kiro/src/server/constants.ts"), "supportsActiveSteering: true", "supportsActiveSteering: false");
  const changes = changesOf(readSurface(root));
  for (const expected of [
    "new rpc:invented.method",
    "new item:invented_item",
    "changed item:run_interrupt_request",
    "changed part:packages/provider-kiro/src/server/constants.ts#supportsActiveSteering",
  ]) assert.ok(changes.includes(expected), `${expected} is not in:\n${changes.join("\n")}`);
});

test("an update needs a decision for a new entry", () => {
  const current: Surface = { ...accepted, "rpc:invented.method": { shape: ["in.a: String"], key: "inventedMethod" }, "cli:invented": { shape: [] } };
  const lists = { surface: accepted, decisions };
  assert.deepEqual(changesOf(current), ["new rpc:invented.method", "new cli:invented"]);
  assert.throws(() => accept(["rpc:invented.method"], undefined, lists, current), /is new/);

  const problems = listProblems(current, decisions);
  assert.ok(problems.includes("rpc:invented.method has no decision."));
  assert.ok(problems.includes("T3 has the CLI invented, but src/models.ts CAPABILITIES has no row for it."), problems.join("\n"));

  // A new entry that the adapter does not use cannot claim an adapter file.
  const next = accept(["rpc:invented.method"], { feature: "files", adapter: "src/turns.ts" }, lists, current);
  assert.ok(listProblems(current, next.decisions).some((line) => line.includes("does not use inventedMethod")));
  assert.deepEqual(compare(next.surface, current).map(({ id }) => id), ["cli:invented"]);

  // A longer name that holds the name, or a comment about it, is not a use of it.
  for (const key of ["TurnCount", "subagents"]) {
    const part: Surface = { ...accepted, "rpc:part": { shape: [], key } };
    const claim: Decisions = { ...decisions, "rpc:part": { feature: "files", adapter: "src/checkpoints.ts" } };
    assert.ok(listProblems(part, claim).some((line) => line.includes(`does not use ${key}`)), key);
  }
});

test("a file that handles an entry under another name must use what the decision names", () => {
  const problems = (entry: string, change: object) =>
    listProblems(accepted, { ...decisions, [entry]: { ...decisions[entry]!, ...change } }).filter((line) => line.startsWith(entry)).join();
  const event = "event:run.created";
  assert.equal(problems(event, {}), "");
  assert.match(problems(event, { through: undefined }), /does not use run\.created/);
  assert.match(problems(event, { adapter: "src/speech.ts" }), /does not use applyThreadStreamItem/);
  // A route names its path, not its method.
  const route = "http:POST /api/auth/clients/revoke";
  assert.equal(problems(route, {}), "");
  assert.match(problems(route, { adapter: "src/speech.ts" }), /does not use \/api\/auth\/clients\/revoke/);
});

test("an entry whose data comes through another call names that call, its file and the proof", () => {
  const entry = "rpc:orchestration.getOlderSettledThreads";
  const row = decisions[entry]!;
  const problems = (change: object) => listProblems(accepted, { ...decisions, [entry]: { ...row, ...change } }).filter((line) => line.startsWith(entry));
  assert.deepEqual(problems({}), []);
  assert.match(problems({ adapter: "src/turns.ts" }).join(), /does not use subscribeShell/);
  assert.match(problems({ from: "rpc:invented" }).join(), /no call of T3/);
  assert.match(problems({ proof: undefined }).join(), /no file and line/);
  assert.match(problems({ from: undefined }).join(), /does not use getOlderSettledThreads/);
});

test("changed T3 code behind a fixed table names the rows to read again", () => {
  const id = "part:packages/provider-kiro/src/server/constants.ts#supportsActiveSteering";
  const current: Surface = { ...accepted, [id]: { shape: ["code: other"] } };
  const [change] = compare(accepted, current);
  assert.match(describe(change!, current, decisions), /read again and correct: src\/models\.ts CAPABILITIES\[kiro\.steer\]/);
});

test("a change below a feature of Skynet names that feature, and a lost part fails", () => {
  const { "command:provider.switch": _, ...rest } = accepted;
  const [change] = compare(accepted, rest);
  assert.match(describe(change!, rest, decisions), /Automatic account switch at a limit/);
  assert.ok(listProblems(rest, decisions).some((line) => line.includes("depends on command:provider.switch, which T3 does not have")));
});

const OLD_DIR = join(PIN_DIR, "../old");
test("an update from the older T3 commit fails with the real changes", { skip: !existsSync(OLD_DIR) && "needs an older T3" }, () => {
  const changes = compare(readSurface(OLD_DIR), readSurface(PIN_DIR)).map(({ kind, id }) => `${kind} ${id}`);
  assert.ok(changes.includes("new desktop:threadNotifications"));
  assert.ok(changes.includes("removed client-setting:sidebarThreadGroupTint"));
  assert.ok(changes.includes("changed rpc:guestShare.list"));
});
