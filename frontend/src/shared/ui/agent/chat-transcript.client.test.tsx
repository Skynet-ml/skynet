/*
 * node --test cannot load .tsx, so this runs through jiti (chat-transcript.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { msg } from "@/shared/lib/messages";

import type { AgentMessage, AgentToolCall } from "./types";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { ChatTranscript } = await import("./chat-transcript");

const MESSAGES: AgentMessage[] = [
  { role: "user", content: "Write the intent" },
  { role: "assistant", content: "Wrote it." },
  { role: "user", content: "Now the metric" },
  { role: "assistant", content: "Writing the metric" },
];

function render(streaming: boolean): string {
  return renderToStaticMarkup(
    <ChatTranscript
      messages={MESSAGES}
      streaming={streaming}
      editAndResend={() => true}
      renderAfterContent={(msg) => <span data-edited-card="">{msg.content}</span>}
    />,
  );
}

function cards(html: string): string[] {
  return [...html.matchAll(/<span data-edited-card="">([^<]*)<\/span>/g)].map((m) => m[1] ?? "");
}

void describe("ChatTranscript after-content", () => {
  // SKY-786: the edited-files card shows only when its turn ends.
  void it("hides the streaming turn's after-content and keeps earlier turns'", () => {
    assert.deepEqual(cards(render(true)), ["Wrote it."]);
  });

  void it("shows every turn's after-content once the stream ends", () => {
    assert.deepEqual(cards(render(false)), ["Wrote it.", "Writing the metric"]);
  });
});

void describe("ChatTranscript rewind and regenerate buttons", () => {
  const html = (props: Partial<React.ComponentProps<typeof ChatTranscript>>) =>
    renderToStaticMarkup(
      <ChatTranscript
        messages={MESSAGES}
        streaming={false}
        editAndResend={() => true}
        {...props}
      />,
    );
  const rewinds = (markup: string) =>
    markup.split(`aria-label="${msg("shared.agent.edit_from_here")}"`).length - 1;

  // T3 shows no rewind for a provider with no rollback (Muse).
  void it("shows a rewind button at each user message only when the chat can rewind", () => {
    assert.equal(rewinds(html({ onRewind: () => {} })), 2);
    assert.equal(rewinds(html({})), 0);
  });

  void it("shows no rewind button on the messages that a fork got from its source", () => {
    assert.equal(rewinds(html({ onRewind: () => {}, rewindFrom: 2 })), 1);
    assert.equal(rewinds(html({ onRewind: () => {}, rewindFrom: 4 })), 0);
  });

  // The CLI cannot take back a turn that runs, so the button stays but does nothing.
  void it("turns each rewind button off while the chat works", () => {
    const off = (markup: string) => markup.match(/<button[^>]*>/g)!.filter(
      (tag) => tag.includes(msg("shared.agent.edit_from_here")) && /aria-disabled="true"/.test(tag),
    ).length;
    assert.equal(off(html({ onRewind: () => {} })), 0);
    assert.equal(off(html({ onRewind: () => {}, rewindDisabled: true })), 2);
  });

  void it("shows the fork button on replies only", () => {
    const forks = (markup: string) =>
      markup.split(`aria-label="${msg("shared.agent.fork")}"`).length - 1;
    assert.equal(forks(html({ onFork: () => {} })), 2);
    assert.equal(forks(html({ onFork: () => {}, messages: MESSAGES.slice(0, 1) })), 0);
    assert.equal(forks(html({})), 0);
  });

  void it("hides every regenerate button when the chat cannot take back turns", () => {
    const regenerate = `aria-label="${msg("shared.agent.regenerate")}"`;
    assert.ok(html({ editable: true }).includes(regenerate));
    assert.equal(html({ editable: false }).includes(regenerate), false);
  });

  // A regenerate sends the prompt as the user's own message.
  void it("shows no regenerate button under a schedule's turn", () => {
    const shown = (scheduled?: { title: string }) =>
      renderToStaticMarkup(
        <ChatTranscript
          messages={[
            { role: "user", content: "Check the build", scheduled },
            { role: "assistant", content: "Green." },
          ]}
          streaming={false}
          editAndResend={() => true}
          renderToolCall={() => null}
          isStepCall={() => false}
        />,
      ).includes(`aria-label="${msg("shared.agent.regenerate")}"`);
    assert.equal(shown(), true);
    assert.equal(shown({ title: "Build" }), false);
  });
});

void describe("ChatTranscript subagent calls", () => {
  const call = (id: string, parentId?: string): AgentToolCall => ({
    id,
    tool: parentId ? "Bash" : "Task",
    reason: "",
    status: "done",
    startedAt: 0,
    endedAt: 1,
    payload: parentId ? { kind: "command", parentId } : { kind: "subagent" },
  });

  // T3 shows a subagent's own calls only inside the subagent's row, so the
  // turn's activity does not list or count them a second time.
  void it("leaves a subagent's own calls out of the turn's activity", () => {
    const html = renderToStaticMarkup(
      <ChatTranscript
        messages={[
          { role: "user", content: "Check the repo" },
          {
            role: "assistant",
            content: "Done.",
            toolCalls: [call("sub-1"), call("child-1", "sub-1"), call("own-1", "missing")],
          },
        ]}
        streaming={false}
        editAndResend={() => true}
        renderToolCall={(c) => <span data-call={c.id} />}
        isStepCall={() => false}
      />,
    );
    assert.deepEqual(
      [...html.matchAll(/data-call="([^"]*)"/g)].map((m) => m[1]),
      ["sub-1", "own-1"],
    );
  });
});

void describe("ChatTranscript scripts", () => {
  void it("keeps a failed script after a later one worked, and hides the calls inside it", () => {
    const code = (id: string, status: AgentToolCall["status"], payload = {}): AgentToolCall => ({
      id,
      tool: "run_code",
      reason: "",
      startedAt: 0,
      endedAt: 1,
      status,
      payload: { kind: "code", ...payload },
    });
    const html = renderToStaticMarkup(
      <ChatTranscript
        messages={[
          { role: "user", content: "Go" },
          {
            role: "assistant",
            content: "Done.",
            toolCalls: [
              code("run-1", "error"),
              code("in-1", "done", { parentId: "run-1" }),
              code("run-2", "done"),
            ],
          },
        ]}
        streaming={false}
        editAndResend={() => true}
        renderToolCall={(c) => <span data-call={c.id} />}
        isStepCall={() => false}
      />,
    );
    assert.deepEqual(
      [...html.matchAll(/data-call="([^"]*)"/g)].map((m) => m[1]),
      ["run-1", "run-2"],
    );
  });
});

void describe("ChatTranscript to-do calls", () => {
  const call = (id: string, tool: string): AgentToolCall => ({
    id,
    tool,
    reason: "",
    status: "done",
    startedAt: 0,
    endedAt: 1,
    payload: {},
  });
  const html = (toolCalls: AgentToolCall[]) =>
    renderToStaticMarkup(
      <ChatTranscript
        messages={[
          { role: "user", content: "Fix the bug" },
          { role: "assistant", content: "Done.", toolCalls },
        ]}
        streaming={false}
        editAndResend={() => true}
        renderToolCall={(c) => <span data-call={c.id} />}
        isStepCall={() => false}
      />,
    );

  // The list shows only above the composer, so its updates are no rows here.
  void it("leaves the to-do list's calls out, for every host's tool name", () => {
    const shown = [
      ...html([
        call("claude", "TodoWrite"),
        call("codex", "update_plan"),
        call("gemini", "write_todos"),
        call("opencode", "todoread"),
        call("bash", "Bash"),
      ]).matchAll(/data-call="([^"]*)"/g),
    ].map((m) => m[1]);
    assert.deepEqual(shown, ["bash"]);
    // A turn with no other call shows only its answer.
    assert.equal(html([call("claude", "TodoWrite")]), html([]));
  });

  void it("keeps them in a subagent's own chat, whose list shows nowhere else", () => {
    const out = renderToStaticMarkup(
      <ChatTranscript
        messages={[
          { role: "user", content: "Fix the bug" },
          { role: "assistant", content: "Done.", toolCalls: [call("todo", "TodoWrite")] },
        ]}
        streaming={false}
        editAndResend={() => true}
        renderToolCall={(c) => <span data-call={c.id} />}
        isStepCall={() => false}
        showTodoCalls
      />,
    );
    assert.match(out, /data-call="todo"/);
  });
});

void describe("ChatTranscript proposed plan", () => {
  const html = (content: string) =>
    renderToStaticMarkup(
      <ChatTranscript
        messages={[
          { role: "user", content: "Plan the change" },
          { role: "assistant", content, plan: "Edit the parser.", proposedPlan: true },
        ]}
        streaming={false}
        editAndResend={() => true}
      />,
    );

  const answer = 'class="text-(length:--chat-font-size,0.875rem) leading-relaxed text-foreground"';

  // The plan card shows the plan; a reply that only repeats it does not show it again.
  void it("hides a reply that only repeats the proposed plan", () => {
    assert.equal(html("Edit the parser.").includes(answer), false);
    assert.ok(html("I will edit the parser.").includes(answer));
  });
});

void describe("ChatTranscript tagged models", () => {
  const html = (extra: Partial<AgentMessage>) =>
    renderToStaticMarkup(
      <ChatTranscript
        messages={[
          { role: "user", content: "Review it", ...extra },
          { role: "assistant", content: "Done." },
        ]}
        streaming={false}
        editAndResend={() => true}
      />,
    );

  // The message text loads later; message-markdown.client.test.tsx checks the tag inside it.
  void it("shows no chip for a tagged model beside the message", () => {
    const out = html({
      content: "Review it with @GPT-6",
      modelTags: [{ value: "codex-cli/gpt", label: "GPT-6 · Codex" }],
    });
    assert.equal(out.includes("data-model-tag"), false);
    assert.equal(out.includes("GPT-6 · Codex"), false);
  });

  void it("shows no tag for text that only looks like one", () => {
    assert.equal(html({ content: "@Opus review it" }).includes("data-model-tag"), false);
  });
});

void describe("ChatTranscript replies before a wake", () => {
  const html = (wake: string) =>
    renderToStaticMarkup(
      <ChatTranscript
        messages={[
          { role: "user", content: "Do it" },
          { role: "assistant", content: "First real reply." },
          { role: "user", content: wake, hidden: true },
          { role: "assistant", content: "Last reply." },
        ]}
        streaming={false}
        editAndResend={() => true}
        renderToolCall={(c) => <span data-call={c.id} />}
        isStepCall={() => true}
      />,
    );

  void it("stay in view after background work ends, and fold after a wizard answer", () => {
    assert.ok(html("[The background work finished; I typed nothing.]").includes("First real reply."));
    assert.equal(html("[Wizard answer]").includes("First real reply."), false);
  });
});
