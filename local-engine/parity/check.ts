/**
 * Compares a T3 checkout with the accepted list and fails when a person must decide something.
 * Run: `node parity/check.ts [checkout]`, default the linked checkout.
 */
import { existsSync, readFileSync } from "node:fs";
import { join, resolve } from "node:path";
import ts from "typescript";
import { OWN_FEATURES, T3_FEATURES, UI_ROOT, type Feature, type FeatureId } from "./features.ts";
import { ENGINE_DIR, PIN_DIR, readSurface, type Surface } from "./surface.ts";
import { FIXED_TABLES, partId, WATCHED, type FixedTable } from "./tables.ts";

/**
 * The decision for one entry. `adapter` is the file that uses it. No `adapter` on an entry that needs one is a gap.
 * `through`: what the adapter file uses for the entry, when the file does not have the name of the entry.
 * `from`: T3 gives the same data through this other entry, which the adapter file uses. `proof` is the place in T3 that shows it.
 */
export type Decision =
  | { readonly feature: string; readonly adapter?: string; readonly through?: string; readonly from?: string; readonly proof?: string }
  /** The user cannot see it. */
  | { readonly internal: string }
  /** Skynet does the same job in its own way, because the user decided so. */
  | { readonly replaced: string };
export type Decisions = Readonly<Record<string, Decision>>;

export interface Change {
  readonly id: string;
  readonly kind: "new" | "removed" | "changed";
  readonly lines: ReadonlyArray<string>;
}

export const SURFACE_FILE = join(import.meta.dirname, "surface.json");
export const DECISIONS_FILE = join(import.meta.dirname, "decisions.json");
export const readJson = <T>(file: string): T => JSON.parse(readFileSync(file, "utf8")) as T;
/** The Skynet repository. The check of the screens needs it. */
export const APP_DIR = join(ENGINE_DIR, "..");

const ADAPTER_DIR = ENGINE_DIR;
const kindOf = (id: string) => id.slice(0, id.indexOf(":"));
const nameOf = (id: string) => id.slice(id.indexOf(":") + 1);
/** Shapes and code that belong to other entries. They must not change silently, but they are not features. */
export const needsDecision = (id: string) => !["type", "part"].includes(kindOf(id));
const ADAPTER_KINDS = new Set([
  "rpc", "http", "command", "event", "item", "request", "thread-stream", "shell-stream", "config-stream", "lifecycle-stream",
  "account-field", "setting", "project-setting", "model-option", "cli",
]);
export const needsAdapter = (id: string) => ADAPTER_KINDS.has(kindOf(id));

export function compare(accepted: Surface, current: Surface): ReadonlyArray<Change> {
  const changes: Change[] = [];
  for (const [id, entry] of Object.entries(current)) {
    const before = accepted[id];
    if (!before) changes.push({ id, kind: "new", lines: [] });
    else {
      const [old, now] = [new Set(before.shape), new Set(entry.shape)];
      const lines = [...before.shape.filter((line) => !now.has(line)).map((line) => `- ${line}`), ...entry.shape.filter((line) => !old.has(line)).map((line) => `+ ${line}`)];
      if (before.key !== entry.key) lines.push(`- key ${before.key}`, `+ key ${entry.key}`);
      if (lines.length > 0) changes.push({ id, kind: "changed", lines });
    }
  }
  for (const id of Object.keys(accepted)) if (!current[id]) changes.push({ id, kind: "removed", lines: [] });
  const order = ["new", "removed", "changed"];
  return changes.sort((a, b) => order.indexOf(a.kind) - order.indexOf(b.kind));
}

const matches = (pattern: string, id: string) =>
  new RegExp(`^${pattern.split("*").map((part) => part.replace(/[.\\+?^${}()|[\]]/g, "\\$&")).join(".*")}$`).test(id);
export const ownFeaturesOn = (id: string) => OWN_FEATURES.filter((own) => own.dependsOn.some((pattern) => matches(pattern, id))).map((own) => own.name);
const tablesOn = (id: string) =>
  FIXED_TABLES.flatMap((table) => Object.entries(table.from).filter(([, parts]) => parts.some((part) => partId(part) === id)).map(([row]) => `${table.file} ${table.name}[${row}]`));

const watchedOn = (id: string) => WATCHED.filter(({ parts }) => parts.some((part) => partId(part) === id)).map(({ why }) => why);

/** The entries that use a shared type, also through other types. */
function usersOfType(surface: Surface, id: string): ReadonlyArray<string> {
  const seen = new Set<string>([id]);
  const queue = [nameOf(id)];
  for (let name = queue.pop(); name !== undefined; name = queue.pop()) {
    const reference = new RegExp(`@${name.replace(/\W/g, "\\$&")}\\b`);
    for (const [user, entry] of Object.entries(surface)) {
      if (seen.has(user) || !entry.shape.some((line) => reference.test(line))) continue;
      seen.add(user);
      if (kindOf(user) === "type") queue.push(nameOf(user));
    }
  }
  return [...seen].filter((user) => kindOf(user) !== "type");
}

const short = (list: ReadonlyArray<string>, max: number) => list.slice(0, max).join(", ") + (list.length > max ? ` and ${list.length - max} more` : "");
/** A long shape shows only the fields that the other side does not have. */
function differing(line: string, others: ReadonlyArray<string>): string {
  if (line.length <= 150) return line;
  const fields = (text: string) => text.slice(2).split(/[;{}]/).map((field) => field.trim()).filter(Boolean);
  const other = new Set(others.filter((entry) => entry[0] !== line[0]).flatMap(fields));
  if (other.size === 0) return line;
  const own = [...new Set(fields(line))].filter((field) => !other.has(field));
  return `${line.slice(0, line.indexOf(": ") + 1)} … ${own.join("; ") || "no other field"} …`;
}
const cut = (line: string) => (line.length > 150 ? `${line.slice(0, 150)}…` : line);

export function describe(change: Change, surface: Surface, decisions: Decisions): string {
  const { id, kind, lines } = change;
  const decision = decisions[id];
  const notes = [
    ...(decision && "feature" in decision ? [`feature: ${decision.feature}${decision.adapter ? `, adapter: ${decision.adapter}` : ""}`] : []),
    ...(decision && "internal" in decision ? [`internal: ${decision.internal}`] : []),
    ...(decision && "replaced" in decision ? [`replaced: ${decision.replaced}`] : []),
    ...(kindOf(id) === "type" ? [`used by: ${short(usersOfType(surface, id), 3) || "nothing in this list"}`] : []),
    ...(tablesOn(id).length > 0 ? [`read again and correct: ${short(tablesOn(id), 4)}`] : []),
    ...watchedOn(id).map((why) => `check ${why}`),
    ...(ownFeaturesOn(id).length > 0 ? [`Skynet's own feature depends on it: ${short(ownFeaturesOn(id), 3)}`] : []),
  ];
  const shown = lines.slice(0, 4).map((line) => cut(differing(line, lines)));
  if (lines.length > shown.length) shown.push(`… ${lines.length - shown.length} more lines`);
  return [`${kind.toUpperCase().padEnd(8)}${id}`, ...[...shown, ...notes].map((line) => `          ${line}`)].join("\n");
}

const parseFile = (file: string) => ts.createSourceFile(file, readFileSync(join(ADAPTER_DIR, file), "utf8"), ts.ScriptTarget.Latest, true);
const textOf = (name: ts.PropertyName) => (ts.isStringLiteralLike(name) || ts.isIdentifier(name) || ts.isNumericLiteral(name) ? name.text : name.getText());

/** The rows of a table in the adapter, with their columns. `null`: the table is gone. A function has no rows. */
function rowsOf(source: ts.SourceFile, name: string): ReadonlyMap<string, ReadonlyArray<string>> | null {
  let rows: Map<string, ReadonlyArray<string>> | null = null;
  const visit = (node: ts.Node): void => {
    if (ts.isVariableDeclaration(node) && node.name.getText() === name && node.initializer) {
      rows = new Map();
      let value = node.initializer;
      while (ts.isAsExpression(value) || ts.isSatisfiesExpression(value)) value = value.expression;
      if (ts.isObjectLiteralExpression(value)) {
        for (const property of value.properties) {
          if (!ts.isPropertyAssignment(property)) continue;
          const row = property.initializer;
          rows.set(textOf(property.name), ts.isObjectLiteralExpression(row) ? row.properties.map((column) => textOf(column.name!)) : []);
        }
      }
    } else if ((ts.isFunctionDeclaration(node) || ts.isMethodDeclaration(node)) && node.name?.getText() === name) rows = new Map();
    ts.forEachChild(node, visit);
  };
  visit(source);
  return rows;
}

function tableProblems(table: FixedTable, clis: ReadonlyArray<string>, source: ts.SourceFile): ReadonlyArray<string> {
  const where = `${table.file} ${table.name}`;
  const rows = rowsOf(source, table.name);
  if (!rows) return [`${where} is gone or has a new name. Correct parity/tables.ts.`];
  const problems: string[] = [];
  const has = (key: string) => table.from[key] !== undefined;
  for (const [row, columns] of rows) {
    if (has("*") || has(row)) continue;
    const loose = columns.filter((column) => !has(`${row}.${column}`) && !has(`*.${column}`));
    if (columns.length === 0) problems.push(`${where}[${row}] names no T3 source in parity/tables.ts.`);
    for (const column of loose) problems.push(`${where}[${row}.${column}] names no T3 source in parity/tables.ts.`);
  }
  if (table.clisWithoutRow) {
    for (const cli of clis) {
      if (!rows.has(cli) && !table.clisWithoutRow[cli]) problems.push(`T3 has the CLI ${cli}, but ${where} has no row for it.`);
    }
  }
  return problems;
}

const adapterFiles = new Map<string, string | null>();
function adapterText(file: string): string | null {
  let text = adapterFiles.get(file);
  if (text === undefined) {
    const path = join(ADAPTER_DIR, file);
    // A name in a comment is not a use of it.
    text = existsSync(path)
      ? ts.transpileModule(readFileSync(path, "utf8"), { compilerOptions: { removeComments: true, target: ts.ScriptTarget.ESNext, module: ts.ModuleKind.ESNext } }).outputText
      : null;
    adapterFiles.set(file, text);
  }
  return text;
}
const uses = (text: string, name: string) => new RegExp(`(?<![\\w$-])${RegExp.escape(name)}(?![\\w$-])`).test(text);
/** The calls and data that the adapter itself names. Only these can give the data of another entry. */
const NAMED_IN_ADAPTER = new Set(["rpc", "command", "item", "setting", "account-field"]);
/** The name that an adapter file has for an entry. */
const usedName = (id: string, surface: Surface) => (kindOf(id) === "rpc" ? surface[id]?.key : kindOf(id) === "http" ? nameOf(id).slice(nameOf(id).indexOf(" ") + 1) : nameOf(id));

/** Problems in Skynet's own lists: a missing or unknown decision, a false claim, a table without a source. */
export function listProblems(current: Surface, decisions: Decisions): ReadonlyArray<string> {
  const problems: string[] = [];
  const ids = Object.keys(current);
  for (const id of ids) {
    if (needsDecision(id) && !decisions[id]) problems.push(`${id} has no decision.`);
    if (/^the (code|file) is gone$/.test(current[id]!.shape[0] ?? "")) problems.push(`${id}: the code moved. Correct parity/tables.ts.`);
  }
  for (const [id, decision] of Object.entries(decisions)) {
    if (!("feature" in decision)) {
      if (!Object.values(decision)[0]) problems.push(`${id} has a decision without a reason.`);
      continue;
    }
    if (!Object.hasOwn(T3_FEATURES, decision.feature)) problems.push(`${id} names the unknown feature ${decision.feature}.`);
    if (decision.adapter === undefined) continue;
    const text = adapterText(decision.adapter);
    const { from, through } = decision;
    if (from !== undefined && (!needsAdapter(from) || !NAMED_IN_ADAPTER.has(kindOf(from)) || !current[from] || !/\S+:\d+/.test(decision.proof ?? "")))
      problems.push(`${id} gets its data from ${from}, but that is no call of T3 or the proof names no file and line.`);
    const source = from ?? id;
    const name = through ?? usedName(source, current);
    if (text === null) problems.push(`${id} names ${decision.adapter}, which does not exist.`);
    else if (name !== undefined && (needsAdapter(source) || through !== undefined) && !uses(text, name)) problems.push(`${id} names ${decision.adapter}, but that file does not use ${name}.`);
  }
  const clis = ids.filter((id) => kindOf(id) === "cli").map(nameOf);
  for (const table of FIXED_TABLES) problems.push(...tableProblems(table, clis, parseFile(table.file)));
  for (const own of OWN_FEATURES) {
    for (const pattern of own.dependsOn) {
      if (!ids.some((id) => matches(pattern, id))) problems.push(`Skynet's own feature "${own.name}" depends on ${pattern}, which T3 does not have.`);
    }
  }
  return problems;
}

/** The screens that `features.ts` names must exist in the Skynet app. */
export function screenProblems(app: string): ReadonlyArray<string> {
  return Object.entries<Feature>(T3_FEATURES).flatMap(([id, { ui }]) =>
    ui.state === "missing" ? [] : ui.files.filter((file) => !existsSync(join(app, UI_ROOT, file))).map((file) => `The feature ${id} names the screen ${file}, which does not exist.`),
  );
}

export interface FeatureState {
  readonly id: FeatureId;
  readonly feature: Feature;
  readonly entries: ReadonlyArray<string>;
  /** Entries that the adapter must use, and the ones that it does not use yet. */
  readonly adapterEntries: number;
  readonly adapterMissing: ReadonlyArray<string>;
  readonly supported: boolean;
}

export function featureStates(decisions: Decisions): ReadonlyArray<FeatureState> {
  return (Object.keys(T3_FEATURES) as FeatureId[]).map((id) => {
    const feature: Feature = T3_FEATURES[id];
    const own = Object.entries(decisions).filter(([, decision]) => "feature" in decision && decision.feature === id);
    const forAdapter = own.filter(([entry]) => needsAdapter(entry));
    const adapterMissing = forAdapter.filter(([, decision]) => !("adapter" in decision)).map(([entry]) => entry);
    const supported = adapterMissing.length === 0 && !feature.refuses && feature.ui.state === "connected" && !feature.ui.lacks;
    return { id, feature, entries: own.map(([entry]) => entry), adapterEntries: forAdapter.length, adapterMissing, supported };
  });
}

export const adapterState = ({ adapterEntries, adapterMissing, feature }: FeatureState): string =>
  adapterMissing.length === 0 && feature.refuses ? "refuses a part"
  : adapterEntries === 0 ? "not needed"
  : adapterMissing.length === 0 ? "done"
  : adapterMissing.length === adapterEntries ? "todo"
  : `part (${adapterEntries - adapterMissing.length} of ${adapterEntries})`;
export const screenState = ({ feature: { ui } }: FeatureState): string =>
  ui.state === "missing" ? "missing" : `${ui.state === "connected" ? "connected" : "exists, not connected"}${ui.lacks ? ", not complete" : ""}`;

export function counts(decisions: Decisions) {
  const states = featureStates(decisions);
  const supported = states.filter((state) => state.supported);
  const list = Object.values(decisions);
  const inFeatures = list.filter((decision) => "feature" in decision).length;
  const supportedEntries = supported.reduce((sum, state) => sum + state.entries.length, 0);
  return {
    features: {
      supported: supported.length,
      todo: states.length - supported.length,
      adapterDone: states.filter((state) => adapterState(state) === "done").length,
      screenExists: states.filter((state) => state.feature.ui.state !== "missing").length,
      screenMissing: states.filter((state) => state.feature.ui.state === "missing").length,
    },
    entries: {
      supported: supportedEntries,
      todo: inFeatures - supportedEntries,
      replaced: list.filter((decision) => "replaced" in decision).length,
      internal: list.filter((decision) => "internal" in decision).length,
    },
  };
}

function main(checkout: string): void {
  const [accepted, decisions] = [readJson<Surface>(SURFACE_FILE), readJson<Decisions>(DECISIONS_FILE)];
  const current = readSurface(checkout);
  const changes = compare(accepted, current);
  const changed = new Set(changes.map((change) => change.id));
  // A new entry prints once, as new.
  const problems = listProblems(current, decisions).filter((line) => !changed.has(line.replace(/ has no decision\.$/, "")));
  if (existsSync(APP_DIR)) problems.push(...screenProblems(APP_DIR));
  else console.log(`The screens were not checked: ${APP_DIR} does not exist.`);

  const { features, entries } = counts(decisions);
  console.log(`Parity gap: ${features.todo} of ${features.todo + features.supported} T3 features are not supported in Skynet yet.`);
  for (const state of featureStates(decisions)) {
    if (!state.supported) console.log(`  ${state.id.padEnd(24)}adapter ${adapterState(state).padEnd(18)}screen ${screenState(state)}`);
  }
  console.log(`Entries: ${entries.supported} supported, ${entries.todo} todo, ${entries.replaced} replaced, ${entries.internal} internal.`);
  console.log(`Screens: ${features.screenExists} exist, ${features.screenMissing} are missing.\n`);

  if (changes.length + problems.length === 0) {
    console.log("The T3 checkout is the same as the accepted list.");
    return;
  }
  for (const change of changes) console.log(describe(change, current, decisions));
  for (const problem of problems) console.log(`PROBLEM ${problem}`);
  const count = (kind: Change["kind"]) => changes.filter((change) => change.kind === kind).length;
  console.log(`\nFAILED: ${count("new")} new, ${count("removed")} removed, ${count("changed")} changed, ${problems.length} problems. Decide each one: see docs/UPDATE.md.`);
  process.exitCode = 1;
}

if (import.meta.main) main(resolve(process.argv[2] ?? PIN_DIR));
