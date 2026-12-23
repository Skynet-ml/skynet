/**
 * The inner side of the code-mode machine: what a script finds on its global object.
 *
 * It runs once in a new machine, before any script, and stays in the machine's saved state. The
 * outer side (`code-mode-machine.mjs`) gives it a few functions that take and return only text,
 * because the outer side trusts nothing from here. It returns the functions that the outer side calls.
 */
(function (host) {
  const global = globalThis;
  const { defineProperty, getOwnPropertyDescriptor, getOwnPropertyNames, getPrototypeOf, keys } = Object;
  // A name that a script may replace, as in a notebook. Every other name of this file is refused.
  const REPLACEABLE = new Set(["log", "preview", "sleep"]);
  const MAX_DEPTH = 10;
  const MAX_ITEMS = 1000;
  const CONSOLE_LINES = 2000;
  const CONSOLE_CHARS = 1024 * 1024;
  const COMMAND_MS = 600_000;
  const WAIT_MS = 30_000;

  const calls = new Map();
  const timers = new Map();
  let lastId = 0;

  // ---- Values as text ----

  /** Reports whether JSON shows the value with nothing lost. */
  function isJson(value, depth = 0) {
    if (value === null || typeof value === "string" || typeof value === "boolean") return true;
    if (typeof value === "number") return Number.isFinite(value);
    if (typeof value !== "object" || depth > 100) return false;
    if (Array.isArray(value)) {
      for (let index = 0; index < value.length; index++) if (!isJson(value[index], depth + 1)) return false;
      return true;
    }
    const parent = getPrototypeOf(value);
    if ((parent !== Object.prototype && parent !== null) || typeof value.toJSON === "function") return false;
    return keys(value).every((key) => {
      const { get, value: item } = getOwnPropertyDescriptor(value, key);
      return !get && isJson(item, depth + 1);
    });
  }

  /** Shows any value, with what JSON would drop: maps, sets, functions, big numbers and cycles. */
  function inspect(value, depth = 0, above = []) {
    if (typeof value === "string") return depth ? JSON.stringify(value) : value;
    if (typeof value === "bigint") return `${value}n`;
    if (typeof value === "symbol") return value.toString();
    if (typeof value === "function") {
      const kind = /^class\b/.test(Function.prototype.toString.call(value)) ? "class" : "function";
      return `[${kind} ${value.name || "without a name"}]`;
    }
    if (typeof value !== "object" || value === null) return Object.is(value, -0) ? "-0" : String(value);
    if (above.includes(value)) return "[circular]";
    if (value instanceof Error) return depth ? `[${value.name}: ${value.message}]` : `${value.name}: ${value.message}`;
    if (value instanceof Date) return Number.isNaN(value.getTime()) ? "Invalid Date" : value.toISOString();
    if (value instanceof RegExp) return String(value);
    if (value instanceof Promise) return "[promise: await it]";
    if (depth >= MAX_DEPTH) return Array.isArray(value) ? "[array]" : "[object]";
    const inside = [...above, value];
    const show = (item) => inspect(item, depth + 1, inside);
    const list = (items, size, open, close, render) => {
      const shown = [];
      for (const item of items) {
        if (shown.length === MAX_ITEMS) {
          shown.push(`... ${size - MAX_ITEMS} more`);
          break;
        }
        shown.push(render(item));
      }
      return shown.length ? `${open} ${shown.join(", ")} ${close}` : `${open}${close}`;
    };
    if (Array.isArray(value)) return list(value, value.length, "[", "]", show);
    if (value instanceof Map)
      return list(value, value.size, `Map(${value.size}) {`, "}", ([key, item]) => `${show(key)} => ${show(item)}`);
    if (value instanceof Set) return list(value, value.size, `Set(${value.size}) {`, "}", show);
    if (ArrayBuffer.isView(value) && value.length !== undefined)
      return list(value, value.length, `${value.constructor.name}(${value.length}) [`, "]", String);
    const names = keys(value);
    const type = getPrototypeOf(value)?.constructor?.name;
    return list(names, names.length, type && type !== "Object" ? `${type} {` : "{", "}", (name) => {
      const { get, value: item } = getOwnPropertyDescriptor(value, name);
      return `${/^[\w$]+$/.test(name) ? name : JSON.stringify(name)}: ${get ? "[getter]" : show(item)}`;
    });
  }

  /** Gives a value's text for the model, and its JSON data for the chat when it has any. */
  function format(value) {
    if (typeof value === "string") return { text: value };
    if (value === null || typeof value !== "object" || !isJson(value)) return { text: inspect(value) };
    const names = keys(value);
    const strings = !Array.isArray(value) && names.length > 0 && names.every((name) => typeof value[name] === "string");
    // Escaped line breaks are hard to read, so a flat object of texts becomes sections.
    if (strings && names.some((name) => value[name].includes("\n")))
      return { text: names.map((name) => `## ${name}\n${value[name]}`).join("\n\n"), json: value };
    return { text: JSON.stringify(value), json: value };
  }

  const print = (part) => host.output(JSON.stringify(part));
  const log = (...values) =>
    print(values.length === 1 ? format(values[0]) : { text: values.map((value) => format(value).text).join(" ") });

  function preview(value, size = 2000) {
    const { text } = format(value);
    if (text.length <= size) return text;
    const head = Math.ceil(size * 0.6);
    return `${text.slice(0, head)}\n... ${text.length - size} ${text.length - size === 1 ? "character" : "characters"} left out ...\n${text.slice(text.length - (size - head))}`;
  }

  // ---- The hidden console ----

  const lines = [];
  let chars = 0;
  let wrote = false;
  const write = (...values) => {
    for (const line of values
      .map((value) => format(value).text)
      .join(" ")
      .split("\n")) {
      const kept = line.slice(0, CONSOLE_CHARS);
      lines.push(kept);
      chars += kept.length;
      wrote = true;
    }
    let drop = 0;
    while (lines.length - drop > CONSOLE_LINES || chars > CONSOLE_CHARS) chars -= lines[drop++].length;
    lines.splice(0, drop);
  };
  const console = {
    tail: (count = 50) => lines.slice(Math.max(0, lines.length - count)).join("\n"),
  };
  for (const name of ["log", "info", "warn", "error", "debug", "trace", "dir", "table"]) console[name] = write;

  // ---- Tool calls ----

  /** Turns a call's arguments into JSON text. What JSON would change in silence is an error. */
  function toJson(value) {
    const seen = [];
    const check = (item, path) => {
      const refuse = (what) => {
        throw new TypeError(`${path} is ${what}, and a tool takes only JSON data.`);
      };
      if (typeof item === "function") refuse("a function");
      if (typeof item === "bigint") refuse("a BigInt");
      if (typeof item === "symbol") refuse("a symbol");
      if (typeof item === "number" && !Number.isFinite(item)) refuse(String(item));
      if (typeof item !== "object" || item === null || typeof item.toJSON === "function") return;
      if (seen.includes(item)) refuse("inside itself");
      for (const [type, name] of [
        [Promise, "a promise. Await it first"],
        [Map, "a Map"],
        [Set, "a Set"],
      ])
        if (item instanceof type) refuse(name);
      seen.push(item);
      if (Array.isArray(item)) item.forEach((entry, index) => check(entry, `${path}[${index}]`));
      else for (const key of keys(item)) check(item[key], `${path}.${key}`);
      seen.pop();
    };
    check(value, "args");
    const text = JSON.stringify(value);
    // `toJSON` can turn an object into anything.
    if (!text?.startsWith("{")) throw new TypeError("args is not an object as JSON, and a tool takes one object.");
    return text;
  }

  /** Sends one request out of the machine. Its answer comes back through `settle`. */
  const request = (kind, name, args) => {
    const text = toJson(args);
    return new Promise((resolve, reject) => {
      const id = ++lastId;
      calls.set(id, { resolve, reject });
      host.call(id, kind, name, text);
    });
  };

  function settle(id, text) {
    const call = calls.get(id);
    if (!call) return;
    calls.delete(id);
    const { ok, value, error, throws, detail, tool } = JSON.parse(text);
    if (ok) call.resolve(value);
    else if (throws)
      call.reject(Object.assign(new Error(error), detail === undefined ? {} : { toolName: tool, error, detail }));
    else call.resolve({ error });
  }

  const functions = {};
  const tools = {};
  defineProperty(tools, "list", { value: () => keys(functions) });

  function callTool(name, args = {}, js = name) {
    if (typeof args !== "object" || args === null || Array.isArray(args))
      throw new TypeError(`${js} takes one object with its arguments, for example ${js}({...}).`);
    return request("call", name, args);
  }

  /** Puts the turn's tools on the global object. They change between turns, and the machine stays. */
  function setTools(text) {
    for (const name of keys(functions)) {
      if (getOwnPropertyDescriptor(global, name)?.value === functions[name]) delete global[name];
      delete functions[name];
      delete tools[name];
    }
    for (const { name, js } of JSON.parse(text)) {
      functions[js] = defineProperty(async (args) => callTool(name, args, js), "name", { value: js });
      defineProperty(tools, js, { value: functions[js], configurable: true, enumerable: true });
      if (!builtIn.has(js))
        defineProperty(global, js, { value: functions[js], configurable: true, enumerable: false, writable: false });
    }
  }

  // ---- Helpers over the tools ----

  const has = (name) => name in functions;
  const missing = (helper, needs) => new Error(`${helper} needs ${needs}, and this chat does not have it.`);
  /** Calls a tool for a helper. A helper gives plain values, so a failure is an exception here. */
  const use = async (name, args) => {
    const result = await callTool(name, args);
    if (result && typeof result === "object" && typeof result.error === "string") throw new Error(result.error);
    return result;
  };
  const quote = (text) => `'${String(text).replaceAll("'", `'\\''`)}'`;
  const commands = new Map();

  /** Reads the text that a command tool returns. */
  function readCommand(result) {
    const text = typeof result === "string" ? result : String(result?.output ?? "");
    const at = text.indexOf("\nOutput:\n");
    const head = text.slice(0, at);
    const exit = /^Process exited with code (-?\d+)$/m.exec(head);
    const session = /^Process running with session ID (\d+)$/m.exec(head);
    if (at < 0 || (!exit && !session)) throw new Error(text || "The command gave no result.");
    return {
      output: text.slice(at + "\nOutput:\n".length),
      exitCode: exit ? Number(exit[1]) : null,
      session: session ? Number(session[1]) : null,
    };
  }

  /** Runs a shell command and waits for its end, or gives back its session at the time limit. */
  async function shell(command, options = {}) {
    if (Array.isArray(command) && command.raw) {
      // As a template tag, each value is quoted, so a file name with a space stays one word.
      const values = [...arguments].slice(1);
      command = command.raw.map((part, index) => part + (index < values.length ? quote(values[index]) : "")).join("");
      options = {};
    }
    if (!has("exec_command")) throw missing("$", "a shell");
    const { cwd, timeout = 120_000 } = options;
    let left = Math.min(Math.max(Number(timeout) || 0, 0), COMMAND_MS);
    const step = () => {
      const wait = Math.min(left, WAIT_MS);
      left -= wait;
      return { yield_time_ms: wait, max_output_tokens: 50_000 };
    };
    let state = readCommand(
      await use("exec_command", { cmd: String(command), ...(cwd ? { workdir: cwd } : {}), ...step() }),
    );
    let output = state.output;
    const { session } = state;
    if (session !== null) commands.set(session, String(command));
    while (state.exitCode === null && left > 0) {
      state = readCommand(await use("write_stdin", { session_id: session, chars: "", ...step() }));
      output += state.output;
    }
    if (state.exitCode !== null) commands.delete(session);
    return {
      stdout: output,
      exitCode: state.exitCode,
      ...(state.exitCode === null ? { running: { session_id: session, command: String(command) } } : {}),
    };
  }

  /** Reads a file whole, with no line numbers. */
  async function file(path, { offset = 1, limit = Infinity } = {}) {
    path = String(path);
    const slice = (text) =>
      offset === 1 && limit === Infinity
        ? text
        : text
            .split("\n")
            .slice(offset - 1, offset - 1 + limit)
            .join("\n");
    // The backend keeps the full text of an output that it had to cut.
    if (path.startsWith("code-output/")) return slice(await request("output", "file", { path }));
    if (has("read_scratch_file")) return slice((await use("read_scratch_file", { path })).text);
    if (!has("read_repo_file")) {
      if (!has("exec_command")) throw missing("file()", "a tool that reads files");
      return slice(await cat(path));
    }
    const found = [];
    for (let line = offset; found.length < limit; ) {
      const page = await use("read_repo_file", {
        path,
        start_line: line,
        ...(limit < Infinity ? { limit: limit - found.length } : {}),
      });
      if (typeof page !== "string") throw new Error(page.note ?? `${path} has no text.`);
      const rows = page.split("\n");
      const cut = /^\.\.\. \(file cut here; .*?(?:start_line=(\d+) for the next part)?\)$/.exec(
        rows.at(-1).replace("; the rest is past the read size limit", ""),
      );
      if (cut) rows.pop();
      for (const row of rows) found.push(row.replace(/^ *\d+ /, ""));
      if (cut && !cut[1]) print({ text: `${path} is longer than the read size limit. file() gave its first part.` });
      if (!cut?.[1]) break;
      line = Number(cut[1]);
    }
    return found.join("\n");
  }

  const cat = async (path) => {
    const { stdout, exitCode } = await shell(`cat -- ${quote(path)}`);
    if (exitCode !== 0) throw new Error(stdout.trim() || `${path} cannot be read.`);
    return stdout;
  };

  /** Writes a file whole. */
  async function writeFile(path, text) {
    if (typeof text !== "string") throw new TypeError("write(path, text) takes the whole file as one string.");
    for (const name of ["write_scratch_file", "write_workspace_file"]) if (has(name)) return use(name, { path, text });
    if (!has("exec_command")) throw missing("write()", "a tool that writes files");
    const folder = path.includes("/") ? `mkdir -p -- ${quote(path.slice(0, path.lastIndexOf("/")) || "/")} && ` : "";
    const { stdout, exitCode } = await shell(`${folder}printf '%s' ${quote(text)} > ${quote(path)}`);
    if (exitCode !== 0) throw new Error(stdout.trim() || `${path} was not written.`);
    return { path, chars: text.length };
  }

  /** Finds the part of a text that is most like the one that an edit looked for. */
  function closest(text, wanted) {
    const words = (line) => new Set(line.match(/\w+/g) ?? []);
    const target = wanted.split("\n").find((line) => line.trim()) ?? "";
    const goal = words(target);
    let best = 0;
    let at = -1;
    const all = text.split("\n");
    all.forEach((line, index) => {
      const own = words(line);
      let shared = 0;
      for (const word of own) if (goal.has(word)) shared++;
      const score = line.trim() === target.trim() ? 2 : (2 * shared) / (own.size + goal.size || 1);
      if (score > best) [best, at] = [score, index];
    });
    if (best < 0.4) return "";
    const size = Math.min(wanted.split("\n").length, 20);
    return `\nThe closest text starts at line ${at + 1}:\n${all
      .slice(at, at + size)
      .join("\n")
      .slice(0, 2000)}`;
  }

  /** Replaces one exact part of a file. */
  async function edit(path, oldText, newText) {
    if (typeof oldText !== "string" || typeof newText !== "string" || !oldText)
      throw new TypeError("edit(path, oldText, newText) takes two strings, and oldText is not empty.");
    if (has("edit_scratch_file")) {
      const result = await callTool("edit_scratch_file", { path, old_text: oldText, new_text: newText });
      if (typeof result?.error !== "string") return result;
      const now = await callTool("read_scratch_file", { path });
      throw new Error(result.error + (typeof now?.text === "string" ? closest(now.text, oldText) : ""));
    }
    if (has("edit_workspace_file")) {
      const result = await callTool("edit_workspace_file", { path, old_text: oldText, new_text: newText });
      if (typeof result?.error !== "string") return result;
      const now = await file(path).catch(() => "");
      throw new Error(result.error + closest(now, oldText));
    }
    if (!has("exec_command")) throw missing("edit()", "a tool that changes files");
    const text = await cat(path);
    if (/\n….*chars cut…\n/.test(text))
      throw new Error(`${path} is too long for edit(). Change it with a shell command.`);
    const count = text.split(oldText).length - 1;
    if (count !== 1)
      throw new Error(
        `oldText is ${count ? `${count} times` : "not"} in ${path}. It must be there exactly once.${count ? "" : closest(text, oldText)}`,
      );
    return writeFile(
      path,
      text.replace(oldText, () => newText),
    );
  }

  // ---- Time ----

  const startTimer =
    (again) =>
    (run, ms = 0, ...values) => {
      if (typeof run !== "function") throw new TypeError("A timer takes a function.");
      const id = ++lastId;
      const wait = Math.max(Number(ms) || 0, again ? 1 : 0);
      timers.set(id, { run: () => run(...values), wait: again ? wait : undefined });
      host.timer(id, wait);
      return id;
    };
  const stopTimer = (id) => {
    if (timers.delete(id)) host.clear(id);
  };
  function fire(id) {
    const timer = timers.get(id);
    if (!timer) return;
    if (timer.wait === undefined) timers.delete(id);
    else host.timer(id, timer.wait);
    timer.run();
  }

  // This machine has no Intl. A wrong number or date with no error is worse than an exception.
  const english = (locales) => locales === undefined || /^en(-US)?$/.test(String(locales));
  defineProperty(Number.prototype, "toLocaleString", {
    configurable: true,
    writable: true,
    value(locales, options = {}) {
      const known = ["minimumFractionDigits", "maximumFractionDigits", "useGrouping"];
      if (!english(locales) || keys(options).some((key) => !known.includes(key)))
        throw new RangeError(
          "This machine formats numbers only as en-US with fraction digits. Build other formats yourself.",
        );
      const number = Number(this);
      if (!Number.isFinite(number)) return number < 0 ? "-∞" : number > 0 ? "∞" : "NaN";
      const { minimumFractionDigits: least = 0, maximumFractionDigits: most = Math.max(least, 3) } = options;
      let [whole, part = ""] = Math.abs(number).toFixed(most).split(".");
      while (part.length > least && part.endsWith("0")) part = part.slice(0, -1);
      if (options.useGrouping !== false) whole = whole.replace(/\B(?=(\d{3})+$)/g, ",");
      return `${number < 0 ? "-" : ""}${whole}${part ? `.${part}` : ""}`;
    },
  });
  for (const name of ["toLocaleString", "toLocaleDateString", "toLocaleTimeString"]) {
    const original = Date.prototype[name];
    defineProperty(Date.prototype, name, {
      configurable: true,
      writable: true,
      value(locales, options) {
        if (!english(locales) || options)
          throw new RangeError(
            "This machine has no date formats with options. Use toISOString() or build the text yourself.",
          );
        return original.call(this);
      },
    });
  }

  // ---- The global object ----

  const helpers = {
    tools,
    searchTools: async (query, max) =>
      request("search", "searchTools", { query: String(query ?? ""), ...(max === undefined ? {} : { max }) }),
    describeTool: async (name) => request("describe", "describeTool", { name: String(name ?? "") }),
    $: shell,
    file,
    write: writeFile,
    edit,
    preview,
    sleep: (ms) => new Promise((resolve) => helpers.setTimeout(resolve, ms)),
    running: () => [...commands].map(([session_id, command]) => ({ session_id, command })),
    log,
    self: Object.freeze({ log }),
    console,
    setTimeout: startTimer(false),
    setInterval: startTimer(true),
    clearTimeout: stopTimer,
    clearInterval: stopTimer,
  };
  for (const name of keys(helpers)) {
    // `tools` stays open for the next turn's tools; its entries are read-only.
    if (typeof helpers[name] === "object" && name !== "tools") Object.freeze(helpers[name]);
    defineProperty(global, name, {
      value: helpers[name],
      configurable: REPLACEABLE.has(name),
      writable: REPLACEABLE.has(name),
      enumerable: false,
    });
  }
  // Code from text would escape the check of the names that a script may not replace.
  delete global.eval;
  const noCode = function Function() {
    throw new TypeError("Code from text does not run here. Write it in the script.");
  };
  for (const sample of [function () {}, async function () {}, function* () {}, async function* () {}])
    defineProperty(getPrototypeOf(sample), "constructor", { value: noCode });
  noCode.prototype = Function.prototype;
  defineProperty(global, "Function", { value: noCode, configurable: false, writable: false });
  const builtIn = new Set(getOwnPropertyNames(global));

  // A script must not change what a later one relies on. Errors stay open: a class of errors sets
  // `this.name`, and a frozen prototype would drop that in silence.
  for (const name of builtIn) {
    const value = getOwnPropertyDescriptor(global, name).value;
    if (name in helpers || name === "globalThis" || value === null || !/^(object|function)$/.test(typeof value))
      continue;
    if (/Error$/.test(name)) continue;
    Object.freeze(value);
    if (typeof value === "function" && value.prototype) Object.freeze(value.prototype);
  }

  // ---- One script ----

  const isUnset = (name) => Boolean(getOwnPropertyDescriptor(global, name)?.get?.unset);

  /** Prepares the script's top-level names: some throw until they are set, the others start as undefined. */
  function declare(text) {
    const { unset, plain } = JSON.parse(text);
    for (const name of unset) {
      const get = () => {
        throw new ReferenceError(`${name} has no value: the line that sets it did not run.`);
      };
      get.unset = true;
      defineProperty(global, name, {
        configurable: true,
        get,
        set: (value) => defineProperty(global, name, { value, configurable: true, writable: true, enumerable: true }),
      });
    }
    for (const name of plain)
      if (!(name in global) || isUnset(name))
        defineProperty(global, name, { value: undefined, configurable: true, writable: true, enumerable: true });
  }

  const describe = (error, inner = true) => {
    if (!(error instanceof Error)) return { name: "", message: `The script threw ${inspect(error, 1)}`, stack: "" };
    const more = inner
      ? [...(Array.isArray(error.errors) ? error.errors : []), ...(error.cause === undefined ? [] : [error.cause])]
      : [];
    return {
      name: String(error.name),
      message: String(error.message),
      stack: String(error.stack ?? ""),
      inner: more
        .slice(0, 5)
        .map((item) => (item instanceof Error ? `${item.name}: ${item.message}` : inspect(item, 1)))
        .concat(more.length > 5 ? [`${more.length - 5} more ${more.length === 6 ? "error" : "errors"}`] : []),
    };
  };

  /** Follows a script to its end and reports its value or its error. */
  function follow(result) {
    const end = (report) => {
      for (const id of timers.keys()) host.clear(id);
      timers.clear();
      host.returned(JSON.stringify(report));
    };
    result
      .then(async (value) => {
        // One level only: a promise further down shows as a placeholder.
        const parent = value && typeof value === "object" ? getPrototypeOf(value) : undefined;
        if (Array.isArray(value)) value = await Promise.all(value);
        else if (parent === Object.prototype) {
          const names = keys(value).filter((name) => getOwnPropertyDescriptor(value, name).value instanceof Promise);
          const values = await Promise.all(names.map((name) => value[name]));
          if (names.length)
            value = Object.assign({ ...value }, Object.fromEntries(names.map((name, index) => [name, values[index]])));
        }
        return value === undefined ? {} : { value: format(value) };
      })
      .then(end, (error) => end({ error: describe(error) }));
  }

  return {
    settle,
    fire,
    setTools,
    declare,
    follow,
    /** Forgets what an earlier script left open. */
    reset: () => {
      calls.clear();
      timers.clear();
      wrote = false;
    },
    /** Says whether the script wrote to the console. The buffer then still has its last line. */
    wrote: () => String(wrote),
    /** Lists the names that a script may not replace. */
    guarded: () => JSON.stringify([...builtIn, ...keys(functions)].filter((name) => !REPLACEABLE.has(name))),
    /** Lists which of these names the script did not set. */
    unset: (text) => JSON.stringify(JSON.parse(text).filter(isUnset)),
    reason: (error) => {
      const { name, message } = describe(error, false);
      return name ? `${name}: ${message}` : message;
    },
  };
});
