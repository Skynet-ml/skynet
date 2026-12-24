/**
 * Pi extension that gives the model the tools of one Skynet agent turn (SKY-327).
 *
 * The backend owns every tool. This extension only forwards: it reads the
 * turn's tool specs from the bridge's GET /tools and sends each call to
 * POST /call. Approvals, wizard writes and stream events stay in the backend.
 * The bridge URL and its per-turn token come from the environment.
 */
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";

type ToolSpec = { name: string; description: string; parameters: Record<string, unknown>; concurrent?: boolean };
type CallReply = {
  ok: boolean;
  text?: string;
  error?: string;
  terminate?: boolean;
  // Only for a model that takes images; Pi sends them after the text.
  images?: { data: string; mimeType: string }[];
};

export default async function (pi: ExtensionAPI) {
  const base = process.env.SKYNET_BRIDGE_URL;
  const token = process.env.SKYNET_BRIDGE_TOKEN;
  if (!base || !token) throw new Error("SKYNET_BRIDGE_URL or SKYNET_BRIDGE_TOKEN is not set");
  const headers = { authorization: `Bearer ${token}`, "content-type": "application/json" };
  const listing = await fetch(`${base}/tools`, { headers });
  if (!listing.ok) throw new Error(`Skynet bridge refused the tool listing: ${listing.status}`);
  const specs = (await listing.json()) as ToolSpec[];
  for (const spec of specs) {
    pi.registerTool({
      name: spec.name,
      label: spec.name,
      description: spec.description,
      parameters: Type.Unsafe(spec.parameters),
      // The backend runs one call at a time, except for a read-only tool or a subagent (SKY-1348). Pi runs a
      // reply's calls at the same time only when every one of them is concurrent.
      executionMode: spec.concurrent ? "parallel" : "sequential",
      async execute(_toolCallId, params) {
        const response = await fetch(`${base}/call`, {
          method: "POST",
          headers,
          body: JSON.stringify({ tool: spec.name, args: params ?? {} }),
        });
        // The bridge sends whitespace while an approval waits, so the body
        // timeout never fires; JSON.parse skips that leading whitespace.
        const reply = JSON.parse(await response.text()) as CallReply;
        if (!reply.ok) throw new Error(reply.error ?? `${spec.name} failed`);
        return {
          content: [
            { type: "text" as const, text: reply.text ?? "" },
            ...(reply.images ?? []).map((image) => ({ type: "image" as const, data: image.data, mimeType: image.mimeType })),
          ],
          details: undefined,
          terminate: reply.terminate === true,
        };
      },
    });
  }
}
