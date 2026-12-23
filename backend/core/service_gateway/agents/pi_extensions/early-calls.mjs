/**
 * Starts the safe tool calls of a script while the model still writes it (early tool calls).
 *
 * The part of the script that is already a whole program runs in a machine of its own, so a call
 * whose arguments come from an earlier result can start too. Nothing leaves that machine except
 * reads that the backend allows (speculative_calls.py): its output, its result and what it stores
 * are thrown away. The real script runs later as always and takes the results that fit.
 */

const AsyncFunction = (async () => {}).constructor;
const CUTS = 20;
const TRIAL_MS = 10_000;
const MAX_OPEN = 16;

/** Reports whether the text is a whole program. This only compiles it; nothing runs. */
function compiles(code) {
  try {
    new AsyncFunction(code);
    return true;
  } catch {
    return false;
  }
}

/** Gives the longest start of the text that is a whole program. */
function wholePart(code) {
  let cuts = 0;
  for (let end = code.length; end > 0 && cuts < CUTS; end--) {
    if (!";\n}".includes(code[end - 1])) continue;
    cuts++;
    const part = code.slice(0, end);
    if (compiles(part)) return part;
  }
  return "";
}

/** Gives the end of the call that starts at `from`, or -1 while its arguments are not complete. */
function callEnd(code, from) {
  for (let at = code.indexOf(")", from); at >= 0; at = code.indexOf(")", at + 1)) {
    if (compiles(`(${code.slice(from, at + 1)}\n)`)) return at + 1;
  }
  return -1;
}

/**
 * Turns an unfinished script into a program that makes the calls which are already complete.
 *
 * `names` holds the script names of the tools that may start early. `calls` changes when a new
 * call can start, so the same program does not run again for each new word.
 */
export function trialProgram(code, names) {
  const whole = wholePart(code);
  const rest = code.slice(whole.length);
  const calls = [];
  const pattern = /\btools\.([\w$]+)\s*\(/g;
  for (let match = pattern.exec(rest); match; match = pattern.exec(rest)) {
    // A read after a call that can write must see that write.
    if (!names.has(match[1])) break;
    const end = callEnd(rest, match.index);
    if (end < 0) break;
    calls.push(rest.slice(match.index, end));
    pattern.lastIndex = end;
  }
  const inWhole = (whole.match(/\btools\.[\w$]+\s*\(/g) ?? []).length;
  return {
    program: `${whole}\n${calls.map((call) => `try { void ${call}.catch(() => {}); } catch {}`).join("\n")}`,
    calls: inWhole + calls.length > 0 ? JSON.stringify([inWhole, calls]) : "",
  };
}

/** Gives one trial its tool function: allowed reads go to the backend, and all else has no answer. */
function trialTools(early, guess, signal) {
  const seen = new Map();
  let open = 0;
  let dead = false;
  return async (name, args) => {
    if (!early.has(name)) dead = true;
    if (!dead && !signal.aborted && open < MAX_OPEN) {
      const key = JSON.stringify([name, args]);
      const nth = seen.get(key) ?? 0;
      seen.set(key, nth + 1);
      open++;
      try {
        const reply = await guess({ name, args, nth });
        if (reply.ok) return reply.value;
      } catch {
        // The real call shows its own error.
      } finally {
        open--;
      }
    }
    return await new Promise(() => {});
  };
}

/**
 * Watches the replies of a turn for a script.
 *
 * `tool` is the name of the script tool, `early` maps the script name of each allowed tool to its
 * own name, `guess` asks the backend for a call, and `trial(program, call, {signal, timeoutMs})`
 * runs a program in a machine of its own whose tools are `call(name, args)`.
 */
export function watchScripts(pi, { tool, early, guess, trial }) {
  const names = new Set(early.keys());
  const allowed = new Set(early.values());
  let index = null;
  let last = "";
  let read = 0;
  let running = null;

  const stop = () => {
    running?.abort();
    running = null;
  };
  pi.on("message_start", () => {
    stop();
    index = null;
  });
  pi.on("message_update", ({ assistantMessageEvent: event }) => {
    if (!event?.type?.startsWith("toolcall_")) return;
    const block = event.partial?.content?.[event.contentIndex];
    if (index === null && block?.name === tool) {
      index = event.contentIndex;
      last = "";
      read = 0;
    }
    // Only the first script of a reply: a later one can depend on what the first one does.
    if (event.contentIndex !== index || typeof block?.arguments?.code !== "string") return;
    const code = block.arguments.code;
    const added = code.slice(read);
    read = code.length;
    if (!/[;\n})]/.test(added)) return;
    const { program, calls } = trialProgram(code, names);
    if (!calls || calls === last) return;
    last = calls;
    stop();
    const control = new AbortController();
    running = control;
    // A trial that fails only means that no call starts early.
    void trial(program, trialTools(allowed, guess, control.signal), {
      signal: control.signal,
      timeoutMs: TRIAL_MS,
    }).catch(() => {});
  });
  // The real script runs now, or the turn is over.
  pi.on("tool_execution_start", stop);
  pi.on("agent_end", stop);
}
