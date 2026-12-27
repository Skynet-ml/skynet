/**
 * Turns the script that the model wrote into the code that the machine runs (code mode).
 *
 * The machine keeps one global object for the whole chat, so a later script must see the variables
 * of an earlier one. A script is also the body of an async function whose last expression is its
 * value. JavaScript has no such mode, so this module rewrites the top level: each declaration
 * becomes an assignment to a global, and the last expression becomes a `return`. The text is moved
 * in pieces that keep their source position, so an error still names the model's own line.
 */

const MAX_ERRORS = 5;

/** Returns a parser that is built on the Babel copy inside `jiti`, which Pi already ships. */
export function createParser(createJiti, base) {
  const jiti = createJiti(base, { fsCache: false });
  return (source) => {
    let ast;
    let fatal;
    const keepTree = () => ({
      name: "keep-tree",
      parserOverride(code, options, parse) {
        try {
          ast = parse(code, { ...options, plugins: [], sourceType: "script", errorRecovery: true });
        } catch (error) {
          fatal = error;
        }
        // Only the tree is needed. An empty one keeps Babel from any further work.
        return parse("", options);
      },
    });
    try {
      jiti.transform({
        source,
        filename: "/script.js",
        ts: false,
        async: true,
        babel: {
          configFile: false,
          babelrc: false,
          parserOpts: { allowReturnOutsideFunction: true, allowAwaitOutsideFunction: true },
          plugins: [keepTree],
        },
      });
    } catch (error) {
      if (!ast && !fatal) fatal = error;
    }
    const errors = (fatal ? [fatal] : (ast?.errors ?? [])).map((error) => ({
      message: String(error.message)
        .replace(/^\/script\.js: /, "")
        .split(/ \(\d+:\d+\)/)[0]
        .split("\n")[0],
      line: error.loc?.line ?? 1,
      column: (error.loc?.column ?? 0) + 1,
    }));
    return { program: fatal ? undefined : ast?.program, errors };
  };
}

/** Lists the names that a declaration's left side binds. */
function boundNames(pattern) {
  if (!pattern) return [];
  switch (pattern.type) {
    case "Identifier":
      return [pattern.name];
    case "ObjectPattern":
      return pattern.properties.flatMap((property) => boundNames(property.argument ?? property.value));
    case "ArrayPattern":
      return pattern.elements.flatMap(boundNames);
    case "AssignmentPattern":
      return boundNames(pattern.left);
    case "RestElement":
      return boundNames(pattern.argument);
    default:
      return [];
  }
}

/** Calls `visit` for each node below `node`; a `false` result keeps it out of that node. */
function walk(node, visit) {
  if (!node || typeof node.type !== "string" || visit(node) === false) return;
  for (const key of Object.keys(node)) {
    if (key === "loc" || key.endsWith("Comments")) continue;
    const child = node[key];
    if (Array.isArray(child)) for (const item of child) walk(item, visit);
    else if (child && typeof child === "object") walk(child, visit);
  }
}

const isFunction = (node) => /Function|^ObjectMethod$|^Class(Private)?Method$/.test(node.type);

/** Finds the outer names that the script sets without a declaration of its own. */
function assignedNames(program) {
  const own = new Set();
  const assigned = [];
  walk(program, (node) => {
    if (node.type === "VariableDeclarator") boundNames(node.id).forEach((name) => own.add(name));
    if (node.type === "CatchClause") boundNames(node.param).forEach((name) => own.add(name));
    if (isFunction(node)) node.params?.flatMap(boundNames).forEach((name) => own.add(name));
    if (/^(Function|Class)/.test(node.type) && node.id?.name) own.add(node.id.name);
    const target =
      node.type === "AssignmentExpression" || /^For(In|Of)Statement$/.test(node.type)
        ? node.left
        : node.type === "UpdateExpression"
          ? node.argument
          : undefined;
    for (const name of boundNames(target)) assigned.push({ name, node });
  });
  return assigned.filter(({ name }) => !own.has(name));
}

/** Text in pieces: each piece knows where it came from, or that the model did not write it. */
class Pieces {
  text = "";
  #pieces = [];

  add(text, source) {
    if (!text) return;
    this.#pieces.push({ start: this.text.length, source });
    this.text += text;
  }

  /** Gives the source offset of an offset in the text. */
  sourceOffset(offset) {
    let found;
    for (const piece of this.#pieces) {
      if (piece.start > offset) break;
      // A made-up piece has no place of its own: the error belongs to the source before it.
      if (piece.source !== undefined) found = piece;
    }
    return found ? found.source + (offset - found.start) : 0;
  }
}

/** Gives the 1-based line and column of an offset. */
function placeOf(text, offset) {
  const before = text.slice(0, offset).split("\n");
  return { line: before.length, column: before[before.length - 1].length + 1 };
}

/** Gives the offset of a 1-based line and column. */
function offsetOf(text, line, column) {
  let start = 0;
  for (let index = 1; index < line; index++) start = text.indexOf("\n", start) + 1;
  return start + column - 1;
}

/** Words the errors that kept a script from its start. */
export function describeParseErrors(source, errors) {
  const lines = source.split("\n");
  const shown = errors.slice(0, MAX_ERRORS).map(({ message, line, column }) => {
    const code = (lines[line - 1] ?? "").trim().slice(0, 200);
    return `Line ${line}, column ${column}: ${message}${code ? `\n    ${code}` : ""}`;
  });
  if (errors.length > MAX_ERRORS)
    shown.push(`${errors.length - MAX_ERRORS} more ${errors.length - MAX_ERRORS === 1 ? "error" : "errors"}`);
  const all = errors.map((error) => error.message).join(" ");
  const hints = [];
  if (/\bimport\b|\bexport\b/.test(all))
    hints.push("Scripts have no modules: the tools and helpers are already there.");
  if (/unterminated (string|template)/i.test(all)) hints.push("Look for a quote or a backtick that needs a backslash.");
  if (/type annotation|flow|typescript/i.test(all) || /^\s*(interface|type)\s+\w+/m.test(source))
    hints.push("Write plain JavaScript with no types.");
  return ["The script has a syntax error. Nothing ran.", ...shown, ...hints.map((hint) => `Hint: ${hint}`)].join("\n");
}

/**
 * Rewrites one script.
 *
 * `guarded` holds the names that a script may not replace: tools, helpers and built-ins. The
 * result is `{error}`, or the code with the names it declares: `unset` ones throw until the script
 * sets them, as `let` and `const` do, and `plain` ones start as undefined.
 */
export function prepare(source, parse, guarded) {
  const tree = parse(source);
  if (source.trimStart().startsWith("{")) {
    // `{a: 1}` alone is an object here, not a block with a label.
    const body = source.trimEnd().replace(/;$/, "");
    const whole = parse(`(${body}\n)`);
    if (whole.errors.length === 0 && whole.program?.body.length === 1) {
      const pieces = new Pieces();
      pieces.add("(async function () {return (");
      pieces.add(body, 0);
      pieces.add("\n)})()");
      const refused = refuse(whole.program, [], guarded);
      return refused ? { error: refused } : finish(source, pieces, [], []);
    }
  }
  if (tree.errors.length > 0 || !tree.program)
    return {
      error: describeParseErrors(
        source,
        tree.errors.length ? tree.errors : [{ message: "Unknown", line: 1, column: 1 }],
      ),
    };

  const { body, directives } = tree.program;
  const unset = [];
  const plain = [];
  const edits = [];
  const moved = [];

  /** Makes a declaration an assignment. In a `for` head it stays an expression with no `;`. */
  const assign = (node, inHead) => {
    const parts = [];
    for (const { id, init } of node.declarations) {
      if (init) parts.push([[id.start, init.end]]);
      else if (node.kind !== "var") parts.push([[id.start, id.end], " = undefined"]);
    }
    const joined = parts.flatMap((part, index) => (index ? [", ", ...part] : part));
    const text = parts.length ? ["(", ...joined, ")"] : [];
    edits.push({ start: node.start, end: node.end, parts: inHead ? text : [...text, ";"] });
  };
  /** Lets a `var` inside a block or a loop reach the global object too. */
  const liftVars = (statement) =>
    walk(statement, (node) => {
      if (isFunction(node) || /^Class/.test(node.type)) return false;
      if (/^For(In|Of)Statement$/.test(node.type) && node.left.kind === "var") {
        const { id } = node.left.declarations[0];
        plain.push(...boundNames(id));
        edits.push({ start: node.left.start, end: node.left.end, parts: [[id.start, id.end]] });
        liftVars(node.body);
        return false;
      }
      if (node.type === "ForStatement" && node.init?.kind === "var") {
        plain.push(...node.init.declarations.flatMap(({ id }) => boundNames(id)));
        assign(node.init, true);
        liftVars(node.body);
        return false;
      }
      if (node.type === "VariableDeclaration" && node.kind === "var") {
        plain.push(...node.declarations.flatMap(({ id }) => boundNames(id)));
        assign(node, false);
        return false;
      }
    });

  for (const node of body) {
    if (node.type === "FunctionDeclaration") {
      // Like a hoisted function: set before the first statement, by name, so a later script can replace it.
      moved.push(node.id.name, " = ", [node.start, node.id.start], [node.id.end, node.end], ";\n");
      plain.push(node.id.name);
      edits.push({ start: node.start, end: node.end, parts: [] });
    } else if (node.type === "ClassDeclaration") {
      unset.push(node.id.name);
      edits.push({
        start: node.start,
        end: node.end,
        parts: [node.id.name, " = ", [node.start, node.end], ";"],
        raw: true,
      });
    } else if (node.type === "VariableDeclaration") {
      (node.kind === "var" ? plain : unset).push(...node.declarations.flatMap(({ id }) => boundNames(id)));
      assign(node, false);
    } else liftVars(node);
  }
  const last = body.findLast((node) => !/^(FunctionDeclaration|EmptyStatement)$/.test(node.type));
  if (last?.type === "ExpressionStatement") {
    const { expression } = last;
    // A parenthesis around the expression is not part of its node, so take the statement without its `;`.
    const end = last.start + source.slice(last.start, last.end).replace(/;$/, "").length;
    edits.push({
      start: last.start,
      end: last.end,
      parts: ["return (", [last.start, Math.max(end, expression.end)], "\n);"],
      raw: true,
    });
  }
  const refused = refuse(tree.program, [...unset, ...plain], guarded);
  if (refused) return { error: refused };

  edits.sort((a, b) => a.start - b.start);
  const pieces = new Pieces();
  const copy = (start, end) => {
    let at = start;
    for (const edit of edits) {
      if (edit.busy || edit.start < at || edit.end > end) continue;
      pieces.add(source.slice(at, edit.start), at);
      edit.busy = true;
      write(edit.parts, edit.raw);
      edit.busy = false;
      at = edit.end;
    }
    pieces.add(source.slice(at, end), at);
  };
  const write = (parts, raw) => {
    for (const part of parts) {
      if (typeof part === "string") pieces.add(part);
      else if (raw) pieces.add(source.slice(...part), part[0]);
      else copy(...part);
    }
  };
  pieces.add("(async function () {");
  write(moved, true);
  if (body.length > 0) copy(body[0].start, source.length);
  // A script of only a string is a directive to the parser, and a value to its writer.
  else if (directives.length > 0)
    write(["return ", [directives.at(-1).value.start, directives.at(-1).value.end]], true);
  pieces.add("\n})()");
  return finish(source, pieces, unset, plain);
}

/** Says which guarded name the script would replace, if any. */
function refuse(program, declared, guarded) {
  const names = [...declared, ...assignedNames(program).map(({ name }) => name)];
  const taken = [...new Set(names.filter((name) => guarded.has(name)))];
  if (taken.length === 0) return "";
  return `The script would replace ${taken.join(", ")}, which ${taken.length > 1 ? "are tools, helpers or built-ins" : "is a tool, a helper or a built-in"}. Nothing ran. Use another name.`;
}

/** Builds the result of `prepare`, with the way back from the machine's positions to the source. */
function finish(source, pieces, unset, plain) {
  const locate = (line, column) => {
    const place = placeOf(source, Math.min(pieces.sourceOffset(offsetOf(pieces.text, line, column)), source.length));
    return { ...place, code: (source.split("\n")[place.line - 1] ?? "").trim().slice(0, 200) };
  };
  return { code: pieces.text, unset: [...new Set(unset)], plain: [...new Set(plain)], locate };
}
