/*
 * node --test cannot load .tsx, so this runs through jiti (HardenTree.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\",\"react-loading-skeleton/dist/skeleton.css\":\"$PWD/src/features/optimizations/components/__fixtures__/style-stub.ts\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { describe, it, mock } from "node:test";
import * as React from "react";
import { createRoot } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";

import { setClientLocale } from "@/shared/lib/runtime-locale";
import type {
  HardeningArtifact,
  HardeningExploit,
  HardeningJob,
  HardeningNoise,
  HardeningSession,
} from "@/shared/types/hardening";
import type { AgentToolCall } from "@/shared/ui/agent/types";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
// A test must never reach the network.
globalThis.fetch = ((input: RequestInfo | URL) => {
  const url = String(input instanceof Request ? input.url : input);
  return Promise.reject(new Error(`unexpected request: ${url}`));
}) as typeof fetch;
const {
  HardenTree,
  LEAD_NODE,
  bestScore,
  cardKeyStep,
  cardStep,
  focusLost,
  keyBelongsElsewhere,
  liveRoundIndex,
  needsReview,
  nodeStatus,
  reviewOrder,
  treeRounds,
} = await import(
  "./HardenTree"
);
const { HardenMetricScreen } = await import("./HardenMetricScreen");
const { HardenSessionDrawer } = await import("./HardenSessionDrawer");
const { JSDOM } = await import("jsdom");

// The tree takes its translator as a prop, so the test sees each key and its params.
const t = (key: string, params?: Record<string, string | number>) =>
  params ? `${key}(${Object.values(params).join("|")})` : key;

function call(tool: string, status: AgentToolCall["status"], score?: number): AgentToolCall {
  return {
    id: `${tool}-${status}`,
    tool,
    reason: "",
    status,
    startedAt: 0,
    endedAt: null,
    payload: score === undefined ? undefined : { score },
  };
}

function session(index: number, status: HardeningSession["status"], calls: AgentToolCall[] = []): HardeningSession {
  return {
    index,
    brief: `Brief ${index}`,
    status,
    transcript: [{ role: "assistant", content: "", toolCalls: calls, model: null }],
    error: null,
  };
}

function exploit(over: Partial<HardeningExploit> = {}): HardeningExploit {
  return {
    id: "e1",
    kind: "case",
    label: "exploit",
    confidence: 0.9,
    reason: "",
    unsure: false,
    patch_diff: "",
    why_md: "",
    user_verdict: null,
    session: 1,
    ...over,
  };
}

function job(over: Partial<HardeningJob> = {}): HardeningJob {
  return {
    id: "job-1",
    status: "running",
    round: 0,
    rounds: 3,
    round_cap_usd: 1,
    reserved_usd: 3,
    spent_usd: 0,
    place: "hosted",
    attacker_model: "attacker-model",
    judge_model: "judge-model",
    view: "black_box",
    preflight_failures: [],
    rounds_detail: [],
    suite_count: 0,
    fixed_count: 0,
    error: null,
    parallel_sessions: 2,
    ...over,
  } as HardeningJob;
}

void describe("treeRounds", () => {
  void it("adds the live sessions as a new round while the attack runs", () => {
    const rounds = treeRounds(job({ live_sessions: [session(1, "running"), session(2, "running")] }));
    assert.equal(rounds.length, 1);
    assert.equal(rounds[0]!.index, 1);
    assert.equal(rounds[0]!.live, true);
    assert.deepEqual(rounds[0]!.briefs, ["Brief 1", "Brief 2"]);
  });

  void it("drops the kept live sessions once the round judges, or the job stops", () => {
    const detail = [{ index: 1, status: "running", exploits: [], fix: null, sessions: [session(1, "done")] }];
    const live = [session(1, "done")];
    const judging = treeRounds(job({ round: 1, rounds_detail: detail as never, live_sessions: live }));
    assert.deepEqual(judging.map((r) => r.live), [false]);
    const stopped = treeRounds(job({ status: "clean_stop", live_sessions: live }));
    assert.equal(stopped.length, 0);
  });

  void it("shows a done session in the live round as waiting for the judge, not clean", () => {
    const liveJob = job({ live_sessions: [session(1, "done"), session(2, "running")] });
    const live = treeRounds(liveJob)[0]!;
    assert.equal(nodeStatus(live.sessions[0]!, live.exploits, live.live), "done");
    const detail = [
      { index: 1, status: "waiting_review", exploits: [exploit()], fix: null, sessions: [session(1, "done"), session(2, "done")] },
    ];
    const judged = treeRounds(job({ status: "waiting_review", round: 1, rounds_detail: detail as never }))[0]!;
    const statuses = judged.sessions.map((s) => nodeStatus(s, judged.exploits.filter((e) => e.session === s.index), judged.live));
    assert.deepEqual(statuses, ["found", "clean"]);
  });

  void it("keeps a round with a status the page does not know, and its lists", () => {
    const detail = [
      { index: 1, status: "failed", fix: null },
      { index: 2, status: "budget_stopped", exploits: [exploit()], fix: null, sessions: [session(1, "stopped" as never)] },
    ];
    const rounds = treeRounds(job({ status: "budget_stop", round: 2, rounds_detail: detail as never }));
    assert.deepEqual(rounds.map((r) => [r.index, r.exploits.length, r.sessions.length]), [[1, 0, 0], [2, 1, 1]]);
    // A session status the page does not know ended the session: no live pulse.
    assert.equal(nodeStatus(rounds[1]!.sessions[0]!, rounds[1]!.exploits), "found");
  });
});

void describe("liveRoundIndex", () => {
  void it("matches the tree's live round while a new round attacks", () => {
    const detail = [{ index: 1, status: "waiting_review", exploits: [], fix: null, sessions: [] }];
    const live = job({ round: 1, rounds_detail: detail as never, live_sessions: [session(1, "running")] });
    assert.equal(liveRoundIndex(live), 2);
    assert.equal(treeRounds(live).at(-1)!.index, 2);
  });

  void it("shows round 1 before the first attack, and the last round after", () => {
    assert.equal(liveRoundIndex(job({ status: "preflight" })), 1);
    const detail = [1, 2].map((index) => ({ index, status: "done", exploits: [], fix: null, sessions: [] }));
    assert.equal(liveRoundIndex(job({ status: "done", round: 2, rounds_detail: detail as never })), 2);
  });
});

void describe("cardStep", () => {
  const cards = ["a", "b", "c"].map((id) => exploit({ id }));

  void it("moves forward and back and wraps at both ends", () => {
    assert.equal(cardStep(cards, null, 1)!.id, "a");
    assert.equal(cardStep(cards, null, -1)!.id, "c");
    assert.equal(cardStep(cards, "a", 1)!.id, "b");
    assert.equal(cardStep(cards, "c", 1)!.id, "a");
    assert.equal(cardStep(cards, "a", -1)!.id, "c");
    assert.equal(cardStep(cards, "gone", 1)!.id, "a");
  });

  void it("returns null with no card to review", () => {
    assert.equal(cardStep([], null, 1), null);
    assert.equal(cardStep([exploit({ id: "v", label: "valid" })], "v", 1), null);
  });

  void it("steps to the next waiting card from a card that needs no verdict", () => {
    const order = [
      exploit({ id: "a", session: 1 }),
      exploit({ id: "x", session: 1, user_verdict: "confirmed" }),
      exploit({ id: "b", session: 2 }),
      exploit({ id: "v", session: 3, label: "valid" }),
    ];
    assert.equal(cardStep(order, "x", 1)!.id, "b");
    assert.equal(cardStep(order, "x", -1)!.id, "a");
    assert.equal(cardStep(order, "v", 1)!.id, "a");
    assert.equal(cardStep(order, "a", -1)!.id, "b");
    // One waiting card: the step wraps back to it.
    assert.equal(cardStep(order.slice(0, 2), "a", 1)!.id, "a");
  });
});

void describe("cardKeyStep", () => {
  const press = (key: string, code: string, over: Partial<KeyboardEvent> = {}, target: unknown = null) =>
    cardKeyStep({ key, code, metaKey: false, ctrlKey: false, altKey: false, ...over, target: target as EventTarget });

  void it("reads the typed letter first, and the physical key for a non-Latin layout", () => {
    assert.equal(press("j", "KeyJ"), 1);
    assert.equal(press("k", "KeyK"), -1);
    assert.equal(press("l", "KeyL"), 0);
    // Dvorak types j on the C key.
    assert.equal(press("j", "KeyC"), 1);
    // The Hebrew layout types het (U+05D7) on the J key and lamed (U+05DC) on the K key.
    // The lint rule bans Hebrew literals outside the catalogs, so build them from code points.
    assert.equal(press(String.fromCodePoint(0x05d7), "KeyJ"), 1);
    assert.equal(press(String.fromCodePoint(0x05dc), "KeyK"), -1);
    // Caps Lock.
    assert.equal(press("J", "KeyJ"), 1);
    // Colemak types n on the J key, so that is no step.
    assert.equal(press("n", "KeyJ"), 0);
  });

  void it("does nothing with a modifier or in a text field", () => {
    assert.equal(press("j", "KeyJ", { ctrlKey: true }), 0);
    assert.equal(press("j", "KeyJ", { metaKey: true }), 0);
    assert.equal(press("k", "KeyK", { altKey: true }), 0);
    assert.equal(press("j", "KeyJ", {}, { closest: () => ({}) }), 0);
    assert.equal(press("j", "KeyJ", {}, { closest: () => null }), 1);
  });
});

void describe("focusLost", () => {
  const body = { isConnected: true } as Element;

  void it("gives focus back only when the drawer took it away", () => {
    assert.equal(focusLost(null, body), true);
    assert.equal(focusLost(body, body), true);
    assert.equal(focusLost({ isConnected: false } as Element, body), true);
    // A round tab or the agent panel that holds focus keeps it.
    assert.equal(focusLost({ isConnected: true } as Element, body), false);
  });
});

void describe("HardenMetricScreen", () => {
  const state = (j: HardeningJob) => ({
    job: j,
    since: null as number | null,
    timed: false,
    loading: false,
    busy: false,
    hasScorer: true,
    start: async () => {},
    verdict: async () => {},
    decideFix: async () => {},
    stop: async () => {},
    retry: async () => {},
  });
  const render = (j: HardeningJob) =>
    renderToStaticMarkup(
      <HardenMetricScreen active guided={false} onBack={() => {}} hardening={state(j)} reflectionModel={null} />,
    );

  void it("draws a done session in the live round as waiting for the judge", () => {
    const html = render(job({ live_sessions: [session(1, "done"), session(2, "running")] }));
    assert.match(html, /data-status="done"/);
    assert.doesNotMatch(html, /data-status="clean"/);
  });

  void it("draws no tree before the first round, and draws it while the job runs", () => {
    assert.doesNotMatch(render(job({ status: "preflight" })), /role="tree"/);
    assert.doesNotMatch(render(job({ status: "preflight_failed", preflight_failures: ["no scorer"] })), /role="tree"/);
    assert.match(render(job({ status: "running" })), /role="tree"/);
  });

  void it("learns the time of each part apart, and only from a part that it saw whole", async () => {
    const dom = new JSDOM("<div id='root'></div>", { url: "https://app.test" });
    Object.assign(globalThis, {
      window: dom.window,
      document: dom.window.document,
      localStorage: dom.window.localStorage,
      IS_REACT_ACT_ENVIRONMENT: true,
    });
    const { expectedWait } = await import("@/shared/lib/wait-estimate");
    let now = 100_000;
    const clocks = [
      mock.method(performance, "now", () => now),
      mock.method(Date, "now", () => now),
    ];
    const learned = () =>
      ["preflight", "round", "fix", "finish"].map((part) => expectedWait(`harden-${part}`));
    const round = (status: string, verdict: "confirmed" | null) =>
      [
        {
          index: 1,
          status,
          exploits: [exploit({ user_verdict: verdict })],
          fix: null,
          sessions: [],
        },
      ] as never;
    /** Mount on `from`, wait `ms`, and show `to`. */
    const pass = async (
      from: Partial<HardeningJob>,
      to: Partial<HardeningJob>,
      ms: number,
      seen: boolean,
    ) => {
      const root = createRoot(document.getElementById("root")!);
      const show = (j: HardeningJob, since: number | null, timed: boolean) =>
        React.act(async () =>
          root.render(
            <HardenMetricScreen
              active
              guided={false}
              onBack={() => {}}
              hardening={{ ...state(j), since, timed }}
              reflectionModel={null}
            />,
          ),
        );
      await show(job(from), seen ? now : null, false);
      now += ms;
      await show(job(to), now, seen);
      await React.act(async () => root.unmount());
    };
    const attack = { status: "running", round: 0 } as const;
    const review = {
      status: "waiting_review",
      round: 1,
      rounds_detail: round("waiting_review", null),
    } as const;
    const draft = {
      status: "running",
      round: 1,
      rounds_detail: round("running", "confirmed"),
    } as const;
    try {
      // The screen opened in the middle, or the part ended without a result.
      await pass({ status: "preflight" }, attack, 9000, false);
      await pass(attack, review, 9000, false);
      await pass({ status: "preflight" }, { status: "preflight_failed" }, 9000, true);
      await pass(attack, { status: "budget_stop" }, 9000, true);
      assert.deepEqual(learned(), [null, null, null, null]);

      await pass({ status: "preflight" }, attack, 2000, true);
      assert.deepEqual(learned(), [2000, null, null, null]);
      await pass(attack, review, 8000, true);
      assert.deepEqual(learned(), [2000, 8000, null, null]);
      const fixed = {
        ...draft,
        status: "waiting_fix",
        rounds_detail: round("waiting_fix", "confirmed"),
      } as const;
      await pass(draft, fixed, 4000, true);
      assert.deepEqual(learned(), [2000, 8000, 4000, null]);
      const last = {
        status: "running",
        round: 3,
        rounds_detail: round("approved", "confirmed"),
      } as const;
      await pass(last, { ...last, status: "done" }, 3000, true);
      assert.deepEqual(learned(), [2000, 8000, 4000, 3000]);
    } finally {
      for (const clock of clocks) clock.mock.restore();
    }
  });

  void it("shows the wait of the first read, and learns only a good read that stayed in view", async () => {
    const dom = new JSDOM("<div id='root'></div>", { url: "https://app.test" });
    Object.assign(globalThis, {
      window: dom.window,
      document: dom.window.document,
      localStorage: dom.window.localStorage,
      IS_REACT_ACT_ENVIRONMENT: true,
    });
    const { expectedWait } = await import("@/shared/lib/wait-estimate");
    const { resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");
    dom.window.localStorage.clear();
    resetLayoutHintsForTests();
    let now = 100_000;
    const clock = mock.method(performance, "now", () => now);
    mock.timers.enable({ apis: ["setInterval"] });
    const { job: _, ...idle } = state(job({}));
    try {
      for (const [end, learned] of [
        [{ loadFailed: true, active: true }, null],
        [{ loadFailed: false, active: false }, null],
        [{ loadFailed: false, active: true }, 6000],
      ] as const) {
        const root = createRoot(document.getElementById("root")!);
        const show = (loading: boolean, active: boolean, loadFailed: boolean) =>
          React.act(async () =>
            root.render(
              <HardenMetricScreen
                active={active}
                guided={false}
                onBack={() => {}}
                hardening={{ ...idle, job: null, loading, loadFailed }}
                reflectionModel={null}
              />,
            ),
          );
        await show(true, true, false);
        assert.equal(document.querySelector('[role="progressbar"]'), null);
        now += 6000;
        await React.act(async () => mock.timers.tick(500));
        const line = document.querySelector('[role="progressbar"]');
        assert.ok(line, "the settings bones show no wait line");
        assert.equal(line.closest('[role="status"]'), null);
        // The settings form needs the whole wizard, so the screen ends on a job.
        await React.act(async () =>
          root.render(
            <HardenMetricScreen
              active={end.active}
              guided={false}
              onBack={() => {}}
              hardening={{ ...state(job({ status: "done" })), loadFailed: end.loadFailed }}
              reflectionModel={null}
            />,
          ),
        );
        assert.equal(expectedWait("harden-load"), learned, JSON.stringify(end));
        await React.act(async () => root.unmount());
      }
    } finally {
      mock.timers.reset();
      clock.mock.restore();
    }
  });
});

void describe("node helpers", () => {
  void it("reads the session status from its tool calls and claims", () => {
    assert.equal(nodeStatus(session(1, "running"), []), "thinking");
    assert.equal(nodeStatus(session(1, "running", [call("run_metric", "running")]), []), "scoring");
    assert.equal(nodeStatus(session(1, "done"), [exploit()]), "found");
    assert.equal(nodeStatus(session(1, "done"), []), "clean");
    assert.equal(nodeStatus(session(1, "failed"), [exploit()]), "failed");
  });

  void it("takes the best score from the claims and the finished metric runs", () => {
    const s = session(1, "running", [call("run_metric", "done", 0.4), call("run_metric", "running", 0.99)]);
    assert.equal(bestScore(s, [exploit({ exploit_score: 0.7 })]), 0.7);
    assert.equal(bestScore(s, []), 0.4);
    assert.equal(bestScore(session(1, "running"), []), null);
  });

  void it("takes the lowest score as the best one for a minimize metric", () => {
    const s = session(1, "running", [call("run_metric", "done", 0.4), call("run_metric", "running", 0.01)]);
    assert.equal(bestScore(s, [exploit({ exploit_score: 0.7 })], true), 0.4);
    assert.equal(bestScore(s, [exploit({ exploit_score: 0.2 })], true), 0.2);
    assert.equal(bestScore(session(1, "running"), [], true), null);
  });

  void it("asks for a review of open exploits and unsure claims, unsure first", () => {
    assert.equal(needsReview(exploit()), true);
    assert.equal(needsReview(exploit({ label: "valid" })), false);
    assert.equal(needsReview(exploit({ label: "valid", unsure: true })), true);
    assert.equal(needsReview(exploit({ user_verdict: "confirmed" })), false);
    const order = reviewOrder([
      exploit({ id: "valid", label: "valid" }),
      exploit({ id: "exploit" }),
      exploit({ id: "unsure", unsure: true }),
    ]);
    assert.deepEqual(order.map((e) => e.id), ["unsure", "exploit", "valid"]);
  });
});

void describe("HardenTree", () => {
  function render(noise: HardeningNoise | null = null, minimize = false) {
    setClientLocale("en");
    const round = {
      index: 1,
      sessions: [
        session(1, "done", [call("run_metric", "done", 0.9)]),
        session(2, "running", [call("read_score", "running")]),
      ],
      exploits: [exploit({ exploit_score: 0.9, base_score: 0.5 })],
      briefs: ["Brief 1", "Brief 2"],
      live: false,
    };
    return renderToStaticMarkup(
      <HardenTree round={round} job={job({ minimize })} selected={1} noise={noise} onOpen={() => {}} t={t} />,
    );
  }

  void it("does not mark a higher score as beating the base for a minimize metric", () => {
    const html = render(null, true);
    assert.doesNotMatch(html, /data-beats/);
    assert.match(html, /submit\.v2\.harden\.node\.vs_base\(0\.5\)/);
  });

  void it("marks a lower score as beating the base for a minimize metric", () => {
    setClientLocale("en");
    const round = {
      index: 1,
      sessions: [session(1, "done", [call("run_metric", "done", 0.8), call("run_metric", "done", 0.2)])],
      exploits: [exploit({ exploit_score: 0.3, base_score: 0.5 })],
      briefs: ["Brief 1"],
      live: false,
    };
    const html = renderToStaticMarkup(
      <HardenTree round={round} job={job({ minimize: true })} selected={1} noise={null} onOpen={() => {}} t={t} />,
    );
    assert.match(html, /data-beats="true"/);
    assert.match(html, /<bdi dir="ltr">0\.2<\/bdi>/);
  });

  void it("draws the lead and each session with its status, score and review badge", () => {
    const html = render();
    assert.match(html, /role="tree"/);
    assert.equal(html.match(/data-node="/g)?.length, 3);
    assert.match(html, new RegExp(`data-node="${LEAD_NODE}" tabindex="-1"`));
    assert.match(html, /data-node="1" tabindex="0"[^>]*aria-current="true"/);
    assert.match(html, /submit\.v2\.harden\.tree\.lead_desc\(2\)/);
    assert.match(html, /data-status="found"/);
    assert.match(html, /data-status="scoring"/);
    assert.equal(html.match(/submit\.v2\.harden\.node\.needs_review/g)?.length, 1);
    assert.match(html, /data-beats="true"/);
    assert.match(html, /submit\.v2\.harden\.node\.vs_base\(0\.5\)/);
    assert.match(html, /motion-safe:animate-pulse/);
    assert.match(html, /attacker-model/);
    assert.doesNotMatch(html, /noise\.title/);
  });

  void it("adds the noise node with the skip reason or the repeat scores", () => {
    const skipped = render({ skipped: true, reason: "deterministic", scores: [], spread: null });
    // The reason is user-language text, so it sits apart from the label in its own bidi island.
    assert.match(skipped, /submit\.v2\.harden\.noise\.skipped <bdi dir="auto">deterministic<\/bdi>/);
    const scored = render({ skipped: false, reason: "", scores: [0.5, 0.75], spread: 0.25 });
    assert.match(scored, /submit\.v2\.harden\.noise\.scores\(0\.5, 0\.75\|0\.25\)/);
  });
});

// The page owns the drawer's focused card; this host plays the page's part.
type DrawerProps = React.ComponentProps<typeof HardenSessionDrawer>;
function DrawerHost({ initial, ...props }: Omit<DrawerProps, "focusCard" | "onFocusCard"> & { initial: string | null }) {
  const [focusCard, setFocusCard] = React.useState<string | null>(initial);
  return <HardenSessionDrawer {...props} focusCard={focusCard} onFocusCard={setFocusCard} />;
}

void describe("HardenSessionDrawer keys after a verdict", () => {
  void it("keeps focus on the card, and J moves on with focus outside the drawer", async () => {
    const dom = new JSDOM("<div id='root'></div>", { url: "https://app.test" });
    Object.assign(globalThis, {
      window: dom.window,
      document: dom.window.document,
      IS_REACT_ACT_ENVIRONMENT: true,
    });
    const cards = [exploit({ id: "e1", session: LEAD_NODE }), exploit({ id: "e2", session: LEAD_NODE })];
    const round = { index: 1, sessions: [], exploits: cards, briefs: ["Brief"], live: false };
    const verdicts: string[] = [];
    const drawer = (busy: boolean) => (
      <DrawerHost
        node={LEAD_NODE}
        round={round}
        canReview
        busy={busy}
        toReview={2}
        initial="e1"
        onVerdict={(id, confirmed) => verdicts.push(`${id}:${confirmed}`)}
        onNextCard={() => {}}
        onClose={() => {}}
        t={t}
      />
    );
    const root = createRoot(document.getElementById("root")!);
    const active = () => (document.activeElement as HTMLElement | null)?.getAttribute("data-exploit") ?? null;
    try {
      await React.act(async () => root.render(drawer(false)));
      assert.equal(active(), "e1");
      const confirm = document.querySelector<HTMLButtonElement>('[data-exploit="e1"] button')!;
      confirm.focus();
      await React.act(async () => confirm.click());
      // The verdict sets busy; the disabled button can no longer hold focus.
      await React.act(async () => root.render(drawer(true)));
      assert.deepEqual(verdicts, ["e1:true"]);
      assert.equal(active(), "e1");
      // Chromium moves focus to the body when the focused button turns disabled.
      (document.activeElement as HTMLElement).blur();
      assert.equal(document.activeElement, document.body);
      await React.act(async () => {
        document.body.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "j", code: "KeyJ", bubbles: true }));
      });
      assert.equal(active(), "e2");
    } finally {
      await React.act(async () => root.unmount());
    }
  });

  void it("leaves J and Esc to an outside menu, and to a layer that handled them", async () => {
    const dom = new JSDOM("<div id='root'></div><div role='menu'><button id='item' role='menuitem'>A</button></div>", {
      url: "https://app.test",
    });
    Object.assign(globalThis, {
      window: dom.window,
      document: dom.window.document,
      IS_REACT_ACT_ENVIRONMENT: true,
    });
    const cards = [exploit({ id: "e1", session: LEAD_NODE }), exploit({ id: "e2", session: LEAD_NODE })];
    const round = { index: 1, sessions: [], exploits: cards, briefs: ["Brief"], live: false };
    let closed = 0;
    const root = createRoot(document.getElementById("root")!);
    const active = () => (document.activeElement as HTMLElement | null)?.getAttribute("data-exploit") ?? null;
    const press = async (target: Element, init: KeyboardEventInit, handled = false) => {
      const event = new dom.window.KeyboardEvent("keydown", { bubbles: true, cancelable: true, ...init });
      if (handled) event.preventDefault();
      await React.act(async () => {
        target.dispatchEvent(event);
      });
      return event;
    };
    try {
      await React.act(async () =>
        root.render(
          <DrawerHost
            node={LEAD_NODE}
            round={round}
            canReview
            busy={false}
            toReview={2}
            initial="e1"
            onVerdict={() => {}}
            onNextCard={() => {}}
            onClose={() => closed++}
            t={t}
          />,
        ),
      );
      assert.equal(active(), "e1");
      const item = document.getElementById("item")!;
      item.focus();
      // J is the menu's typeahead: the drawer neither takes it nor moves focus.
      const j = await press(item, { key: "j", code: "KeyJ" });
      assert.equal(j.defaultPrevented, false);
      assert.equal(document.activeElement, item);
      await press(item, { key: "Escape" });
      assert.equal(closed, 0);
      // A menu or modal that closed on Esc called preventDefault first.
      await press(document.body, { key: "Escape" }, true);
      assert.equal(closed, 0);
      // Inside the drawer, its own dialog role does not block the keys.
      const card = document.querySelector('[data-exploit="e1"]')!;
      await press(card, { key: "j", code: "KeyJ" });
      assert.equal(active(), "e2");
      await press(card, { key: "Escape" });
      assert.equal(closed, 1);
      // A menu inside the drawer still owns its keys: only the panel itself is exempt.
      const inner = document.createElement("div");
      inner.setAttribute("role", "menu");
      inner.innerHTML = "<button id='inner' role='menuitem'>B</button>";
      document.querySelector('[role="dialog"]')!.appendChild(inner);
      const innerItem = document.getElementById("inner")!;
      const ringed = () => document.querySelector("[data-exploit].ring-2")?.getAttribute("data-exploit");
      await press(card, { key: "k", code: "KeyK" });
      assert.equal(ringed(), "e1");
      innerItem.focus();
      const innerJ = await press(innerItem, { key: "j", code: "KeyJ" });
      assert.equal(innerJ.defaultPrevented, false);
      assert.equal(document.activeElement, innerItem);
      assert.equal(ringed(), "e1");
      await press(innerItem, { key: "Escape" });
      assert.equal(closed, 1);
      inner.remove();
    } finally {
      await React.act(async () => root.unmount());
    }
  });

  // Mounts the page in review with these claims, one session per claim's session.
  const reviewPage = async (exploits: HardeningExploit[], over: Partial<HardeningJob> = {}) => {
    const dom = new JSDOM("<div id='root'></div>", { url: "https://app.test" });
    Object.assign(globalThis, {
      window: dom.window,
      document: dom.window.document,
      IS_REACT_ACT_ENVIRONMENT: true,
    });
    const sessions = [...new Set(exploits.map((e) => e.session ?? 1))].map((i) => session(i, "done"));
    const j = job({
      status: "waiting_review",
      round: 1,
      rounds_detail: [{ index: 1, status: "waiting_review", exploits, fix: null, briefs: ["Brief"], sessions }],
      ...over,
    });
    const hardening = {
      job: j,
      since: null,
      timed: false,
      loading: false,
      busy: false,
      hasScorer: true,
      start: async () => {},
      verdict: async () => {},
      decideFix: async () => {},
      stop: async () => {},
      retry: async () => {},
    };
    const root = createRoot(document.getElementById("root")!);
    const active = () => (document.activeElement as HTMLElement | null)?.getAttribute("data-exploit") ?? null;
    const toReview = (inDrawer: boolean) =>
      [...document.querySelectorAll<HTMLButtonElement>("button")].find(
        (b) =>
          b.textContent?.startsWith("submit.v2.harden.drawer.to_review") &&
          (b.closest('[role="dialog"]') !== null) === inDrawer,
      )!;
    const click = async (button: HTMLButtonElement) => React.act(async () => button.click());
    const pressJ = async () =>
      React.act(async () => {
        document.body.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "j", code: "KeyJ", bubbles: true }));
      });
    await React.act(async () =>
      root.render(<HardenMetricScreen active guided={false} onBack={() => {}} hardening={hardening} reflectionModel={null} />),
    );
    return { root, active, toReview, click, pressJ };
  };

  void it("steps the drawer's to-review button from the card that J moved to", async () => {
    // c1 waits for a verdict; c2 is a valid case and needs none.
    const { root, active, toReview, click, pressJ } = await reviewPage([
      exploit({ id: "c1", session: 1 }),
      exploit({ id: "c2", session: 1, label: "valid" }),
    ]);
    try {
      await click(toReview(false));
      assert.equal(active(), "c1");
      await pressJ();
      assert.equal(active(), "c2");
      // The page steps from c2, where the user is, so it lands on the one pending card.
      await click(toReview(true));
      assert.equal(active(), "c1");
      // Again from c1 it wraps to c1: the page state stays the same, and focus still lands there.
      (document.activeElement as HTMLElement).blur();
      await click(toReview(true));
      assert.equal(active(), "c1");
    } finally {
      await React.act(async () => root.unmount());
    }
  });

  void it("steps to-review across sessions from a card that needs no verdict, and wraps", async () => {
    const { root, active, toReview, click, pressJ } = await reviewPage([
      exploit({ id: "a", session: 1 }),
      exploit({ id: "x", session: 1, user_verdict: "confirmed" }),
      exploit({ id: "b", session: 2 }),
      exploit({ id: "c", session: 3 }),
    ]);
    try {
      await click(toReview(false));
      assert.equal(active(), "a");
      await pressJ();
      assert.equal(active(), "x");
      // From x, the next waiting card is b in the next session, not a again.
      await click(toReview(true));
      assert.equal(active(), "b");
      await click(toReview(true));
      assert.equal(active(), "c");
      // From the last card, it wraps to the first.
      await click(toReview(true));
      assert.equal(active(), "a");
    } finally {
      await React.act(async () => root.unmount());
    }
  });
});

const ARTIFACT: HardeningArtifact = {
  kind: "html",
  views: [
    { exploit_id: "c1", session: 1, content: "<main>c1 view</main>", error: null },
    { exploit_id: "e1", session: LEAD_NODE, content: "<main>e1 view</main>", error: null },
    { exploit_id: "e2", session: LEAD_NODE, content: null, error: "view_invalid" },
  ],
};

void describe("HardenSessionDrawer with an artifact", () => {
  const cards = [
    exploit({ id: "e1", session: LEAD_NODE, why_md: "Why e1 text" }),
    exploit({ id: "e2", session: LEAD_NODE, why_md: "Why e2 text" }),
  ];
  const round = { index: 1, sessions: [], exploits: cards, briefs: ["Brief"], live: false };

  void it("draws each session's view in a frame, and the catalog for a view with no page", () => {
    const html = renderToStaticMarkup(
      <DrawerHost
        node={LEAD_NODE}
        round={round}
        canReview
        busy={false}
        toReview={2}
        initial="e1"
        onVerdict={() => {}}
        onNextCard={() => {}}
        onClose={() => {}}
        artifact={ARTIFACT}
        t={t}
      />,
    );
    assert.equal(html.match(/<iframe/g)?.length, 1);
    assert.doesNotMatch(html, /Why e1 text/);
    assert.match(html, /Why e2 text/);
    assert.equal(html.match(/data-hardening-bar="verdict"/g)?.length, 1);
  });

  void it("takes the verdict from the bar outside the frames, not from the cards", async () => {
    const dom = new JSDOM("<div id='root'></div>", { url: "https://app.test" });
    Object.assign(globalThis, {
      window: dom.window,
      document: dom.window.document,
      IS_REACT_ACT_ENVIRONMENT: true,
    });
    const verdicts: string[] = [];
    const nexts: Array<string | undefined> = [];
    const root = createRoot(document.getElementById("root")!);
    try {
      await React.act(async () =>
        root.render(
          <DrawerHost
            node={LEAD_NODE}
            round={round}
            canReview
            busy={false}
            toReview={2}
            initial="e1"
            onVerdict={(id, confirmed) => verdicts.push(`${id}:${confirmed}`)}
            onNextCard={(from) => nexts.push(from)}
            onClose={() => {}}
            artifact={ARTIFACT}
            t={t}
          />,
        ),
      );
      assert.equal(document.querySelectorAll("[data-exploit] button").length, 0);
      const bar = document.querySelector('[data-hardening-bar="verdict"]')!;
      assert.equal(bar.closest("[data-exploit]"), null);
      const barButton = (label: string) =>
        [...bar.querySelectorAll<HTMLButtonElement>("button")].find((b) => b.textContent === label)!;
      await React.act(async () => barButton("submit.v2.harden.exploit.reject").click());
      await React.act(async () => barButton("submit.v2.harden.exploit.skip").click());
      assert.deepEqual(verdicts, ["e1:false"]);
      assert.deepEqual(nexts, ["e1"]);
    } finally {
      await React.act(async () => root.unmount());
    }
  });

  void it("shows which card the bar acts on, keeps focus there after a verdict, and hides skip with nothing to review", async () => {
    const dom = new JSDOM("<div id='root'></div>", { url: "https://app.test" });
    Object.assign(globalThis, {
      window: dom.window,
      document: dom.window.document,
      IS_REACT_ACT_ENVIRONMENT: true,
    });
    const verdicts: string[] = [];
    const drawer = (busy: boolean, toReview: number, canReview = true) => (
      <DrawerHost
        node={LEAD_NODE}
        round={round}
        canReview={canReview}
        busy={busy}
        toReview={toReview}
        initial={null}
        onVerdict={(id, confirmed) => verdicts.push(`${id}:${confirmed}`)}
        onNextCard={() => {}}
        onClose={() => {}}
        artifact={ARTIFACT}
        t={t}
      />
    );
    const root = createRoot(document.getElementById("root")!);
    const active = () => document.activeElement?.getAttribute("data-exploit");
    const barButtons = () =>
      [...document.querySelectorAll<HTMLButtonElement>('[data-hardening-bar="verdict"] button')].map(
        (b) => b.textContent,
      );
    try {
      // Opened while the round runs, the drawer has no bar. A poll then makes the round wait for review.
      await React.act(async () => root.render(drawer(false, 2, false)));
      const panel = document.querySelector<HTMLElement>('[role="dialog"]')!;
      assert.equal(document.activeElement === panel, true, "the panel keeps focus");
      await React.act(async () => root.render(drawer(false, 2)));
      // The first card's ring names the bar's target, but the poll does not move focus or scroll the user.
      assert.match(document.querySelector('[data-exploit="e1"]')!.className, /ring-2/);
      assert.equal(document.activeElement === panel, true, "the panel keeps focus");
      // A click on another card makes it the bar's target.
      const second = document.querySelector<HTMLElement>('[data-exploit="e2"]')!;
      await React.act(async () => second.dispatchEvent(new dom.window.Event("pointerdown", { bubbles: true })));
      assert.match(second.className, /ring-2/);
      await React.act(async () => {
        [...document.querySelectorAll<HTMLButtonElement>('[data-hardening-bar="verdict"] button')]
          .find((b) => b.textContent === "submit.v2.harden.exploit.reject")!
          .click();
      });
      assert.deepEqual(verdicts, ["e2:false"]);
      verdicts.length = 0;
      // Focus that enters a card's frame picks the card and stays in the frame.
      const frame = document.querySelector<HTMLIFrameElement>('[data-exploit="e1"] iframe')!;
      await React.act(async () => frame.focus());
      assert.match(document.querySelector('[data-exploit="e1"]')!.className, /ring-2/);
      assert.equal(document.activeElement === frame, true, "the frame keeps focus");
      const confirm = [...document.querySelectorAll<HTMLButtonElement>('[data-hardening-bar="verdict"] button')].find(
        (b) => b.textContent === "submit.v2.harden.exploit.confirm",
      )!;
      confirm.focus();
      await React.act(async () => confirm.click());
      await React.act(async () => root.render(drawer(true, 2)));
      assert.deepEqual(verdicts, ["e1:true"]);
      // Busy disabled the pressed button; focus is back on the card, not on the body.
      assert.equal(active(), "e1");
      await React.act(async () => root.render(drawer(false, 0)));
      assert.deepEqual(barButtons(), ["submit.v2.harden.exploit.confirm", "submit.v2.harden.exploit.reject"]);
    } finally {
      await React.act(async () => root.unmount());
    }
  });
});

void describe("keyBelongsElsewhere", () => {
  const event = (target: unknown, defaultPrevented = false) => ({
    key: "j",
    code: "KeyJ",
    metaKey: false,
    ctrlKey: false,
    altKey: false,
    defaultPrevented,
    target: target as EventTarget,
  });

  void it("leaves menus, dialogs and handled keys alone, but not the drawer itself", () => {
    const own = {} as Element;
    assert.equal(keyBelongsElsewhere(event(null, true)), true);
    assert.equal(keyBelongsElsewhere(event({ closest: () => ({}) })), true);
    assert.equal(keyBelongsElsewhere(event({ closest: () => own }), own), false);
    assert.equal(keyBelongsElsewhere(event({ closest: () => null })), false);
    // The page's own J and K have no drawer to exempt: any dialog owns the key.
    assert.equal(cardKeyStep(event({ closest: () => own })), 0);
    assert.equal(cardKeyStep(event({ closest: () => own }), own), 1);
  });
});
