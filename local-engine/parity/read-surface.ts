/**
 * Prints the surface of one T3 checkout as JSON: `node read-surface.ts <checkout> <pin>`.
 *
 * T3's real schemas give the calls, commands, events, items, settings, tools and their fields. Only facts that have no
 * schema (raw HTTP routes, client files, user docs) come from the TypeScript syntax tree or from file names.
 * A checkout without `node_modules` borrows the third-party packages of `<pin>`, never its T3 packages.
 */
import { createHash } from "node:crypto";
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { join, relative } from "node:path";
import { pathToFileURL } from "node:url";
import ts from "typescript";
import type { Entry } from "./surface.ts";
import { allParts, partId, type Part } from "./tables.ts";

const [root, pin] = process.argv.slice(2) as [string, string];
const [rootUrl, pinUrl] = [pathToFileURL(root).href, pathToFileURL(pin).href];

registerHooks({
  resolve(specifier, context, next) {
    try {
      return next(specifier, context);
    } catch (error) {
      if (/^([./]|node:|file:)/.test(specifier)) throw error;
      const found = next(specifier, { ...context, parentURL: (context.parentURL ?? "").replace(rootUrl, pinUrl) });
      const isT3 = found.url.startsWith(pinUrl) && !found.url.includes("/node_modules/");
      return isT3 ? { ...found, url: found.url.replace(pinUrl, rootUrl) } : found;
    }
  },
});

type Module = Record<string, any>;
const load = (path: string): Promise<Module> => import(pathToFileURL(join(root, path)).href);

const entries: Record<string, Entry> = {};
function add(id: string, shape: ReadonlyArray<string>, key?: string) {
  if (entries[id]) throw new Error(`Two entries are named ${id}.`);
  entries[id] = { shape, ...(key === undefined ? {} : { key }) };
}
const hash = (text: string) => createHash("sha256").update(text).digest("hex").slice(0, 12);
const byName = <T>(items: Iterable<T>, name: (item: T) => string) => [...items].sort((a, b) => (name(a) < name(b) ? -1 : 1));

// ---- Schemas to text. The text describes the wire format.

type Ast = any;
const encoded = (ast: Ast): Ast => (ast.encoding ? encoded(ast.encoding.at(-1).to) : ast);
/** `annotate` and `optional` copy a node but keep this part, so it identifies a named schema. */
const identity = (ast: Ast): unknown => {
  const wire = encoded(ast);
  if (wire._tag === "Objects") return wire.propertySignatures.length > 0 ? wire.propertySignatures : wire.indexSignatures;
  return wire._tag === "Union" ? wire.types : undefined;
};
const names = new Map<unknown, { name: string; ast: Ast }>();
const usedNames = new Set<string>();
/** The unnamed types that `text` is inside of. JSON values contain themselves. */
const open = new Set<unknown>();

function text(ast: Ast, expand = false): string {
  const wire = encoded(ast);
  const named = names.get(identity(ast));
  if (named && !expand) {
    usedNames.add(named.name);
    return `@${named.name}`;
  }
  const key = identity(ast);
  if (key === undefined) return unnamed(wire);
  if (open.has(key)) return "(itself)";
  open.add(key);
  const result = unnamed(wire);
  open.delete(key);
  return result;
}
function unnamed(wire: Ast): string {
  switch (wire._tag) {
    case "Objects": return `{ ${fields(wire).join("; ")} }`;
    case "Union": return byName(new Set<string>(wire.types.map((type: Ast) => text(type))), (part) => part).join(" | ");
    case "Arrays": return wire.elements.length === 0 ? `Array<${wire.rest.map((item: Ast) => text(item)).join(", ")}>` : `[${[...wire.elements.map((item: Ast) => text(item)), ...wire.rest.map((item: Ast) => `...${text(item)}`)].join(", ")}]`;
    case "Literal": return JSON.stringify(wire.literal);
    case "Enum": return wire.enums.map(([, value]: [string, unknown]) => JSON.stringify(value)).sort().join(" | ");
    case "TemplateLiteral": return `\`${wire.parts.map((part: Ast) => (part._tag === "Literal" ? part.literal : `\${${part._tag}}`)).join("")}\``;
    case "Suspend": return text(wire.thunk());
    case "Declaration": return wire.typeParameters.length > 0 ? `Declared<${wire.typeParameters.map((item: Ast) => text(item)).join(", ")}>` : "Declared";
    default: return String(wire._tag);
  }
}
const fields = (wire: Ast): string[] => [
  ...byName(wire.propertySignatures as Ast[], (field) => String(field.name)).map((field) => `${String(field.name)}${encoded(field.type).context?.isOptional ? "?" : ""}: ${text(field.type)}`),
  ...wire.indexSignatures.map((field: Ast) => `[${field.parameter._tag}]: ${text(field.type)}`),
];
/** One line for each field. Other types give one line. */
function lines(schema: Ast, prefix = ""): string[] {
  const wire = encoded(schema.ast ?? schema);
  if (["Void", "Never", "Undefined"].includes(wire._tag)) return [];
  return wire._tag === "Objects" ? fields(wire).map((line) => prefix + line) : [`${prefix.replace(/\.$/, "") || "value"}: ${text(wire, wire._tag !== "Union" || wire.types.length < 40)}`];
}
/** Splits a union on its tag field. `tags` reads the values of that field. */
function members(schema: Ast): Ast[] {
  const ast = schema.ast ?? schema;
  // The stream unions have a compact wire format without a tag. The union before that step has the names.
  const wire = ast._tag === "Union" ? ast : encoded(ast);
  if (wire._tag === "Suspend") return members(wire.thunk());
  return wire._tag === "Union" ? wire.types.flatMap(members) : [wire];
}
function tags(member: Ast, field: string): string[] {
  const signature = encoded(member).propertySignatures?.find((item: Ast) => item.name === field);
  if (!signature) throw new Error(`A union member has no ${field}.`);
  return members(signature.type).map((literal) => String(literal.literal));
}
function addUnion(kind: string, schema: Ast, field: string) {
  const shapes = new Map<string, string[]>();
  for (const member of members(schema)) for (const tag of tags(member, field)) shapes.set(tag, [...(shapes.get(tag) ?? []), ...lines(member)]);
  for (const [tag, shape] of byName(shapes, ([name]) => name)) add(`${kind}:${tag}`, [...new Set(shape)].filter((line) => !line.startsWith(`${field}: `)));
}
function addFields(kind: string, schema: Ast) {
  const wire = encoded(schema.ast);
  for (const field of byName(wire.propertySignatures as Ast[], (item) => String(item.name))) add(`${kind}:${String(field.name)}`, [text(field.type)]);
}

// ---- TypeScript syntax trees, for facts without a schema.

const parsed = new Map<string, ts.SourceFile>();
function source(path: string): ts.SourceFile {
  let file = parsed.get(path);
  if (!file) parsed.set(path, (file = ts.createSourceFile(path, readFileSync(join(root, path), "utf8"), ts.ScriptTarget.Latest, true, path.endsWith(".json") ? ts.ScriptKind.JSON : path.endsWith("x") ? ts.ScriptKind.TSX : ts.ScriptKind.TS)));
  return file;
}
function walk(node: ts.Node, visit: (node: ts.Node) => void) {
  visit(node);
  ts.forEachChild(node, (child) => walk(child, visit));
}
function files(folder: string): string[] {
  return readdirSync(join(root, folder), { recursive: true, withFileTypes: true })
    .filter((entry) => entry.isFile() && /\.tsx?$/.test(entry.name) && !/\.(test|gen|d)\.|testing|testkit|fixture|fake/i.test(entry.name) && !entry.parentPath.includes("node_modules"))
    .map((entry) => relative(root, join(entry.parentPath, entry.name)))
    .sort();
}
const printer = ts.createPrinter({ removeComments: true });
const print = (node: ts.Node) => printer.printNode(ts.EmitHint.Unspecified, node, node.getSourceFile()).replace(/\s+/g, " ");
const nameOf = (node: ts.Node) => ("name" in node && node.name ? (node.name as ts.Node).getText().replace(/^["']|["']$/g, "") : undefined);

// ---- Contracts.

for (const file of files("packages/contracts/src")) {
  for (const [name, value] of Object.entries(await load(file))) {
    const ast = (value as { ast?: Ast } | null)?.ast;
    if (!ast?._tag) continue;
    const key = identity(ast);
    const known = names.get(key);
    if (key !== undefined && (!known || name < known.name)) names.set(key, { name, ast });
  }
}

const rpc = await load("packages/contracts/src/rpc.ts");
const orchestration = await load("packages/contracts/src/orchestrationV2.ts");
const settings = await load("packages/contracts/src/settings.ts");
const project = await load("packages/contracts/src/t3ProjectFile.ts");
const server = await load("packages/contracts/src/server.ts");
const keybindings = await load("packages/contracts/src/keybindings.ts");
const model = await load("packages/contracts/src/model.ts");

const rpcKeys = new Map<string, string>();
for (const value of [...Object.values(rpc), ...Object.values(orchestration)]) {
  if (value && typeof value === "object" && Object.getPrototypeOf(value) === Object.prototype) {
    for (const [key, method] of Object.entries(value)) if (typeof method === "string") rpcKeys.set(method, key);
  }
}
for (const [method, call] of byName(rpc["WsRpcGroup"].requests as Map<string, any>, ([name]) => name)) {
  const stream = call.successSchema.success !== undefined && call.successSchema.error !== undefined;
  add(`rpc:${method}`, [
    ...lines(call.payloadSchema, "in."),
    ...lines(stream ? call.successSchema.success : call.successSchema, stream ? "stream." : "out."),
    ...lines(call.errorSchema, "error."),
  ], rpcKeys.get(method));
}

addUnion("command", orchestration["OrchestrationV2Command"], "type");
addUnion("event", orchestration["OrchestrationV2DomainEvent"], "type");
addUnion("item", orchestration["OrchestrationV2TurnItem"], "type");
addUnion("thread-stream", orchestration["OrchestrationV2ThreadStreamItem"], "kind");
addUnion("shell-stream", orchestration["OrchestrationV2ShellStreamItem"], "kind");
addUnion("config-stream", server["ServerConfigStreamEvent"], "type");
addUnion("lifecycle-stream", server["ServerLifecycleStreamEvent"], "type");
for (const kind of tags(orchestration["OrchestrationV2RuntimeRequest"].ast, "kind").sort()) add(`request:${kind}`, []);
for (const group of encoded(orchestration["OrchestrationV2ProviderCapabilities"].ast).propertySignatures) {
  for (const field of encoded(group.type).propertySignatures ?? []) add(`capability:${String(group.name)}.${String(field.name)}`, [text(field.type)]);
}
addFields("account-field", server["ServerProvider"]);
addFields("setting", settings["ServerSettings"]);
addFields("client-setting", settings["ClientSettingsSchema"]);
addFields("project-setting", settings["ProjectSettingsOverrides"]);
addFields("project-file", project["T3ProjectFile"]);
addFields("project-script", project["T3ProjectFileScript"]);
addUnion("model-option", model["ProviderOptionDescriptor"], "type");
for (const command of keybindings["STATIC_KEYBINDING_COMMANDS"]) add(`key:${command}`, []);

// ---- Server.

const httpGroups = async (kind: string, file: string, api: string) => Object.entries<any>((await load(file))[api].groups).map(([name, group]) => ({ kind, name, group }));
for (const { kind, name: groupName, group } of [
  ...(await httpGroups("http", "packages/contracts/src/environmentHttp.ts", "EnvironmentHttpApi")),
  // T3's hosted service between computers and phones, not its server.
  ...(await httpGroups("relay", "packages/contracts/src/relay.ts", "RelayApi")),
]) {
  for (const endpoint of Object.values<any>(group.endpoints)) {
    const payload = [...endpoint.payload.values()].flatMap((entry: any) => entry.schemas);
    add(`${kind}:${endpoint.method} ${endpoint.path}`, [
      `group: ${groupName}`,
      ...(["params", "query", "headers"] as const).flatMap((part) => (endpoint[part] ? lines(endpoint[part], `${part}.`) : [])),
      ...payload.flatMap((schema: Ast) => lines(schema, "in.")),
      ...[...endpoint.success].flatMap((schema: Ast) => lines(schema, "out.")),
      ...[...endpoint.error].map((schema: Ast) => `error: ${text(schema.ast)}`),
    ].filter((line, index, all) => all.indexOf(line) === index));
  }
}

const serverFiles = files("apps/server/src");
const providerFiles = readdirSync(join(root, "packages")).filter((name) => name.startsWith("provider-") && name !== "provider-testing").flatMap((name) => files(`packages/${name}/src`));
for (const file of serverFiles) {
  if (!/HttpRouter\.add\(|router\.add\(/.test(readFileSync(join(root, file), "utf8"))) continue;
  walk(source(file), (node) => {
    if (!ts.isCallExpression(node) || !/^(HttpRouter|router)\.add$/.test(node.expression.getText())) return;
    const [method, path] = node.arguments;
    const id = `http:${method!.getText().replace(/"/g, "")} ${path!.getText().replace(/^["`]|["`]$/g, "")}`;
    if (!entries[id]) add(id, [`file: ${file}`]);
  });
}

for (const driver of (await load("apps/server/src/provider/builtInDrivers.ts"))["BUILT_IN_DRIVERS"]) {
  add(`cli:${driver.driverKind}`, [
    ...Object.entries(driver.metadata).filter(([, value]) => typeof value !== "object" && typeof value !== "function").map(([key, value]) => `${key}: ${JSON.stringify(value)}`),
    `reads usage: ${driver.usage !== undefined}`,
    ...lines(driver.configSchema, "setting."),
  ]);
}

const usersOf = (name: string) => [...serverFiles, ...providerFiles].filter((file) => new RegExp(/\w$/.test(name) ? `\\b${name}\\b` : name).test(readFileSync(join(root, file), "utf8")));
function flatten(node: ts.Expression, prefix: string): string[] {
  if (!ts.isObjectLiteralExpression(node)) return [`${prefix}: ${print(node)}`];
  return node.properties.flatMap((property) =>
    ts.isPropertyAssignment(property) ? flatten(property.initializer, prefix ? `${prefix}.${nameOf(property)}` : nameOf(property)!) : [`${prefix} ${print(property)}`],
  );
}
for (const file of usersOf("OrchestrationV2ProviderCapabilities")) {
  walk(source(file), (node) => {
    if (ts.isSatisfiesExpression(node) && node.type.getText() === "OrchestrationV2ProviderCapabilities" && ts.isVariableDeclaration(node.parent)) {
      add(`cli-capabilities:${nameOf(node.parent)}`, flatten(node.expression, "").sort());
    }
  });
}

const toolkits = "apps/server/src/mcp/toolkits";
for (const folder of readdirSync(join(root, toolkits)).sort()) {
  const file = `${toolkits}/${folder}/tools.ts`;
  if (!existsSync(join(root, file))) continue;
  for (const value of Object.values(await load(file))) {
    for (const [name, tool] of Object.entries<any>(value?.tools ?? {})) {
      if (!entries[`mcp-tool:${name}`]) add(`mcp-tool:${name}`, [`toolkit: ${folder}`, ...lines(tool.parametersSchema, "in."), ...lines(tool.successSchema, "out.")]);
    }
  }
}

// ---- Code behind the fixed tables of the adapter.

function readPart(part: Part): string[] {
  if ("usersOf" in part) return usersOf(part.usersOf);
  if (!existsSync(join(root, part.file))) return ["the file is gone"];
  let found: ts.Node | undefined;
  walk(source(part.file), (node) => {
    if ("symbol" in part) {
      if (!found && nameOf(node) === part.symbol && !ts.isImportSpecifier(node)) found = node;
    } else if (ts.isStatement(node) && !ts.isBlock(node) && node.getText().includes(part.around)) found = node;
  });
  return found ? [`code: ${hash(print(found))}`] : ["the code is gone"];
}
for (const part of allParts()) if (!entries[partId(part)]) add(partId(part), readPart(part));

// ---- Web and desktop client, and user docs.

for (const file of readdirSync(join(root, "apps/web/src/routes")).sort()) add(`route:${file.replace(/\.tsx?$/, "")}`, []);
const literalIds = new Set<string>();
for (const file of files("apps/web/src/components")) {
  walk(source(file), (node) => {
    if (ts.isStringLiteralLike(node) && /^(action|slash):[\w:.-]+$/.test(node.text)) literalIds.add(node.text);
  });
}
for (const id of [...literalIds].sort()) add(id.replace("action:", "palette:"), []);
walk(source("apps/web/src/components/settings/settingsSearch.ts"), (node) => {
  if (!ts.isObjectLiteralExpression(node)) return;
  const value = (name: string) => node.properties.find((property) => nameOf(property) === name);
  const [id, title, to] = [value("id"), value("title"), value("to")].map((property) => (property && ts.isPropertyAssignment(property) ? print(property.initializer) : undefined));
  if (id && title && to && /^".*"$/.test(id) && !entries[`settings-row:${id.slice(1, -1)}`]) add(`settings-row:${id.slice(1, -1)}`, [`title: ${title}`, `page: ${to}`]);
});
walk(source("packages/contracts/src/ipc.ts"), (node) => {
  if (!ts.isInterfaceDeclaration(node) || node.name.text !== "DesktopBridge") return;
  for (const member of node.members) add(`desktop:${nameOf(member)}`, [print(member)]);
});

for (const file of readdirSync(join(root, "docs/user"), { recursive: true }).map(String).filter((name) => name.endsWith(".md")).sort()) {
  const seen = new Map<string, string[]>();
  let heading = "";
  for (const line of readFileSync(join(root, "docs/user", file), "utf8").split("\n")) {
    if (/^##? /.test(line)) heading = line.replace(/^#+ /, "").trim();
    else if (line.trim()) seen.set(heading, [...(seen.get(heading) ?? []), line.trim()]);
  }
  for (const [name, body] of seen) add(`doc:${file.replace(/\.md$/, "")}#${name}`, [`text: ${hash(body.join(" "))}`]);
}

const messages = JSON.parse(readFileSync(join(root, "apps/web/src/i18n/translations/en.json"), "utf8")) as Record<string, unknown>;
const plain = (value: unknown): string => (typeof value === "string" ? value : Array.isArray(value) ? value.map(plain).join("") : value && typeof value === "object" ? Object.values(value).map(plain).join("") : "");
add("ui-text:all", [...new Set(Object.values(messages).map((value) => plain(value).replace(/\s+/g, " ").trim()))].sort());

// ---- Named types that the entries use. A new field deep in a payload shows here.

const byTypeName = new Map([...names.values()].map((item) => [item.name, item.ast]));
const done = new Set<string>();
for (let next = [...usedNames]; next.length > 0; next = [...usedNames].filter((name) => !done.has(name))) {
  for (const name of next) {
    done.add(name);
    add(`type:${name}`, lines(byTypeName.get(name)));
  }
}

// `write` with a callback: stdout is a pipe, and T3's modules hold timers that keep the process alive.
process.stdout.write(JSON.stringify(entries), () => process.exit(0));
