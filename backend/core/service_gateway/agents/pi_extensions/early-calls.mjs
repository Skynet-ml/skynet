/**
 * Starts the safe tool calls of a script while the model still writes it (early tool calls).
 *
 * The part of the script that is already a whole program runs in a machine of its own, so a call
 * whose arguments come from an earlier result can start too. Nothing leaves that machine except
 * reads that the backend allows (speculative_calls.py): its output, its result and what it stores
 * are thrown away. The real script runs later as always and takes the results that fit.
 */

const AsyncFunction = (async () => {}).constructor;
// Each new piece of a script compiles parts of it again, so both the tries and the length have a limit.
const CUTS = 20;
const MAX_SCRIPT = 8_000;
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

/**
 * Gives the end of the call that starts at `from`, or -1 while its arguments are not complete.
 *
 * `tries.left` counts the failed tries that all calls of one program may still use.
 */
function callEnd(code, from, tries) {
  for (let at = code.indexOf(")", from); at >= 0 && tries.left > 0; at = code.indexOf(")", at + 1)) {
    if (compiles(`(${code.slice(from, at + 1)}\n)`)) return at + 1;
    tries.left--;
  }
  return -1;
}

// A call by its plain name or through `tools`; the shell helper is also a template tag.
const CALL = /(?<![\w$.])(?:tools\s*\.\s*)?([\w$]+)\s*[(`]/g;
// The helpers of code-mode-prelude.js that can change something.
const HELPERS = ["$", "write", "edit"];

/**
 * Turns an unfinished script into a program that makes the calls which are already complete.
 *
 * `names` holds the script names of the tools that may start early, and `others` those of all other
 * tools. `calls` changes when a new call can start, so the same program does not run again for each
 * new word.
 */
export function trialProgram(code, names, others = []) {
  // `file` reads through a read tool, and that tool must be on the list too.
  const reads = new Set([...names, "file"]);
  const barriers = new Set([...others, ...HELPERS]);
  const whole = wholePart(code);
  const rest = code.slice(whole.length);
  const calls = [];
  const tries = { left: CUTS };
  for (let match = CALL.exec(rest); match; match = CALL.exec(rest)) {
    // A read after a call that can write must see that write.
    if (barriers.has(match[1])) break;
    if (!reads.has(match[1])) continue;
    const end = callEnd(rest, match.index, tries);
    if (end < 0) break;
    calls.push(rest.slice(match.index, end));
    CALL.lastIndex = end;
  }
  CALL.lastIndex = 0;
  const inWhole = [...whole.matchAll(CALL)].filter(([, name]) => reads.has(name) || barriers.has(name)).length;
  const started = calls.map((call) => `try { void ${call}.catch(() => {}); } catch {}`);
  return {
    // The machine takes no new call after a script's end, so this one waits for the calls that follow from a result.
    program: `${whole}\n${started.join("\n")}\nawait new Promise(() => {});`,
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
 * own name, `others` lists the script names of all other tools, and `guess` asks the backend for a
 * call. `trials` is the machine for the trials (early-trial.mjs), and `saved` gives the state that
 * they start from.
 */
export function watchScripts(pi, { tool, early, others, guess, trials, saved }) {
  const names = new Set(early.keys());
  const allowed = new Set(early.values());
  let index = null;
  let last = "";
  let read = 0;
  let running = null;
  let broken = false;

  // The real script needs none of this, so an error here only ends the early calls of the turn.
  const on = (name, handler) =>
    pi.on(name, (event) => {
      if (broken) return;
      try {
        handler(event);
      } catch (error) {
        broken = true;
        console.error(`Early calls stopped: ${error}`);
        trials.close();
      }
    });
  const stop = () => {
    running?.abort();
    running = null;
  };
  on("message_start", () => {
    stop();
    index = null;
  });
  on("message_update", ({ assistantMessageEvent: event }) => {
    if (!event?.type?.startsWith("toolcall_")) return;
    const block = event.partial?.content?.[event.contentIndex];
    if (index === null && block?.name === tool) {
      index = event.contentIndex;
      last = "";
      read = 0;
      trials.warm();
    }
    // Only the first script of a reply: a later one can depend on what the first one does.
    if (event.contentIndex !== index || typeof block?.arguments?.code !== "string") return;
    const code = block.arguments.code;
    const added = code.slice(read);
    read = code.length;
    // The trial that already runs goes on, so the calls it found stay early.
    if (code.length > MAX_SCRIPT || !/[;\n})]/.test(added)) return;
    const { program, calls } = trialProgram(code, names, others);
    if (!calls || calls === last) return;
    last = calls;
    stop();
    const control = new AbortController();
    running = control;
    trials.run(saved(), program, trialTools(allowed, guess, control.signal), {
      signal: control.signal,
      timeoutMs: TRIAL_MS,
    });
  });
  // The real script runs now, or the turn is over.
  on("tool_execution_start", stop);
  on("agent_end", () => {
    stop();
    trials.close();
  });
}
