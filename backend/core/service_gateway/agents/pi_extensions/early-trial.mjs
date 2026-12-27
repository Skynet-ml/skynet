/**
 * The machine that tries a partial script (early tool calls).
 *
 * It is a second thread with the same machine as the real scripts (code-mode-machine.mjs). Before
 * each trial it goes back to the state of the real machine, and nothing of a trial goes the other
 * way. The thread stays between trials, because its start takes longer than most trials.
 */

// A trial only finds calls. One that computes for longer has no early calls.
const COMPUTE_MS = 1_000;
// How long a stopped trial may take to end before its thread ends.
const STOP_MS = 3_000;

export class TrialMachine {
  #startThread;
  #tools;
  #thread;
  #trial;
  #count = 0;

  /** `startThread` starts a machine thread, and `tools` lists the `{name, js}` of the turn's tools. */
  constructor(startThread, tools) {
    this.#startThread = startThread;
    this.#tools = tools;
  }

  /** Starts the thread and its parser, so that the first trial does not wait for them. */
  warm() {
    if (!this.#thread) this.#post(null, "0");
  }

  /**
   * Runs a program from the state `saved`. It ends the trial before it.
   *
   * `call(name, args)` answers a tool call; a call without an answer waits until the trial ends.
   */
  run(saved, code, call, { signal, timeoutMs }) {
    if (signal.aborted) return;
    this.#stop();
    const trial = { run: this.#post(saved, code), call };
    this.#trial = trial;
    const stop = () => this.#trial === trial && this.#stop();
    signal.addEventListener("abort", stop, { once: true });
    trial.timer = setTimeout(stop, timeoutMs);
  }

  /** Ends the thread. A later trial starts a new one. */
  close() {
    this.#end();
    void this.#thread?.terminate();
    this.#thread = undefined;
  }

  /** Sends one program to the thread, which takes its messages in order. */
  #post(saved, code) {
    const thread = (this.#thread ??= this.#open());
    const run = `early-${++this.#count}`;
    thread.postMessage({ type: "load", state: saved?.data, stateKey: saved?.key });
    thread.postMessage({ type: "tools", list: this.#tools });
    thread.postMessage({ type: "run", run, code, computeMs: COMPUTE_MS });
    return run;
  }

  #open() {
    const thread = this.#startThread();
    thread.unref();
    const lost = () => {
      if (this.#thread === thread) this.close();
    };
    thread.on("error", lost);
    thread.on("exit", lost);
    thread.on("message", (message) => {
      const trial = this.#trial;
      if (!trial || message.run !== trial.run) return;
      if (message.type === "done") this.#end();
      // Every other request leaves the machine, so it gets no answer.
      if (message.type !== "call" || message.kind !== "call") return;
      void trial.call(message.name, JSON.parse(message.args)).then((value) => {
        if (this.#trial !== trial) return;
        const reply = JSON.stringify({ ok: true, value });
        this.#thread?.postMessage({ type: "settle", run: trial.run, id: message.id, reply });
      });
    });
    return thread;
  }

  /** Stops the present trial, and the thread too when it does not answer. */
  #stop() {
    const thread = this.#thread;
    const run = this.#trial?.run;
    if (!run) return;
    this.#end();
    const timer = setTimeout(() => this.#thread === thread && this.close(), STOP_MS);
    timer.unref();
    const ended = (message) => {
      if (message.type !== "done" || message.run !== run) return;
      clearTimeout(timer);
      thread.off("message", ended);
    };
    thread.on("message", ended);
    thread.postMessage({ type: "stop", run });
  }

  /** Forgets the present trial. */
  #end() {
    clearTimeout(this.#trial?.timer);
    this.#trial = undefined;
  }
}
