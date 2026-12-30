"use client";

import * as React from "react";
import Amp from "@lobehub/icons/es/Amp";
import Aws from "@lobehub/icons/es/Aws";
import Anthropic from "@lobehub/icons/es/Anthropic";
import Antigravity from "@lobehub/icons/es/Antigravity";
import Cerebras from "@lobehub/icons/es/Cerebras";
import ClaudeCode from "@lobehub/icons/es/ClaudeCode";
import Cline from "@lobehub/icons/es/Cline";
import CodeBuddy from "@lobehub/icons/es/CodeBuddy";
import Codex from "@lobehub/icons/es/Codex";
import Cohere from "@lobehub/icons/es/Cohere";
import Crusoe from "@lobehub/icons/es/Crusoe";
import Cursor from "@lobehub/icons/es/Cursor";
import DeepInfra from "@lobehub/icons/es/DeepInfra";
import DeepSeek from "@lobehub/icons/es/DeepSeek";
import Devin from "@lobehub/icons/es/Devin";
import Fireworks from "@lobehub/icons/es/Fireworks";
import Friendli from "@lobehub/icons/es/Friendli";
import Gemini from "@lobehub/icons/es/Gemini";
import GithubCopilot from "@lobehub/icons/es/GithubCopilot";
import Goose from "@lobehub/icons/es/Goose";
import IconAvatar from "@lobehub/icons/es/features/IconAvatar";
import Grok from "@lobehub/icons/es/Grok";
import IBM from "@lobehub/icons/es/IBM";
import Groq from "@lobehub/icons/es/Groq";
import Junie from "@lobehub/icons/es/Junie";
import KiloCode from "@lobehub/icons/es/KiloCode";
import Kimi from "@lobehub/icons/es/Kimi";
import Kiro from "@lobehub/icons/es/Kiro";
import LangChain from "@lobehub/icons/es/LangChain";
import Meta from "@lobehub/icons/es/Meta";
import Minimax from "@lobehub/icons/es/Minimax";
import Mistral from "@lobehub/icons/es/Mistral";
import Moonshot from "@lobehub/icons/es/Moonshot";
import Morph from "@lobehub/icons/es/Morph";
import Nebius from "@lobehub/icons/es/Nebius";
import Novita from "@lobehub/icons/es/Novita";
import Nvidia from "@lobehub/icons/es/Nvidia";
import OpenAI from "@lobehub/icons/es/OpenAI";
import OpenCode from "@lobehub/icons/es/OpenCode";
import OpenRouter from "@lobehub/icons/es/OpenRouter";
import Qoder from "@lobehub/icons/es/Qoder";
import Qwen from "@lobehub/icons/es/Qwen";
import SambaNova from "@lobehub/icons/es/SambaNova";
import Snowflake from "@lobehub/icons/es/Snowflake";
import Stepfun from "@lobehub/icons/es/Stepfun";
import Tencent from "@lobehub/icons/es/Tencent";
import Together from "@lobehub/icons/es/Together";
import Upstage from "@lobehub/icons/es/Upstage";
import XAI from "@lobehub/icons/es/XAI";
import XiaomiMiMo from "@lobehub/icons/es/XiaomiMiMo";
import ZAI from "@lobehub/icons/es/ZAI";
import { getRuntimeEnv } from "@/shared/lib/runtime-env";
import { AVATAR_RING, Fx, GmiCloud, Pi, Reflection, ThinkingMachines } from "@/shared/ui/brand-marks";
import { HardDrives, Plug } from "@/shared/ui/icons";
import { bundledFit, fitTransform, measureFit, type LogoFit } from "@/shared/ui/logo-fit";
import { cn } from "@/shared/lib/utils";

type LoadedLogo = { url: string; mono: boolean; fit: LogoFit } | null;

// One fetch per slug for the whole page: every row that shows a lab shares it.
const logoRequests = new Map<string, Promise<LoadedLogo>>();

/**
 * Fetch a lab's SVG once, and hand it out as a same-origin object URL.
 *
 * The object URL keeps the third-party SVG inert (an image or a mask never
 * runs its scripts) and lets a CSS mask use it without a CORS check.
 */
function loadLogo(slug: string): Promise<LoadedLogo> {
  let request = logoRequests.get(slug);
  if (!request) {
    request = fetch(`${getRuntimeEnv().apiUrl}/models/logos/${encodeURIComponent(slug)}`)
      .then(async (response) => {
        if (!response.ok) return null;
        const svg = await response.text();
        const url = URL.createObjectURL(new Blob([svg], { type: "image/svg+xml" }));
        return { url, mono: /<svg data-tone="mono"/.test(svg), fit: await measureFit(url) };
      })
      .catch(() => null);
    logoRequests.set(slug, request);
  }
  return request;
}

/**
 * Brand mark for a model lab or BYOK provider slug.
 *
 * Every known brand has one square tile in its official colors, the same in
 * light and dark mode and in every screen. The artwork has one size in every
 * tile (`logo-fit.ts`). A slug with no bundled tile (an ACP
 * registry agent, a new lab) takes the icon the backend serves
 * (`/models/logos/{slug}`): a full-color icon is on a white tile, and a one-color
 * icon is white on a black tile.
 * A custom endpoint has its own server tile, in the shape of the brands.
 * An unknown slug falls back to a neutral plug tile, so
 * the row still reads as a connection. `dir="ltr"` keeps the mark upright
 * under RTL.
 */
export function ProviderLogo({ slug, size = 28 }: { slug: string; size?: number }) {
  const [loaded, setLoaded] = React.useState<{ slug: string; logo: LoadedLogo } | null>(null);
  const bundled = renderAgent(slug, size) ?? renderBrand(slug, size);
  const hasBundled = bundled !== null || slug === "custom";

  React.useEffect(() => {
    if (hasBundled) return;
    let cancelled = false;
    void loadLogo(slug).then((logo) => {
      if (!cancelled) setLoaded({ slug, logo });
    });
    return () => {
      cancelled = true;
    };
  }, [slug, hasBundled]);

  if (slug === "custom") {
    return (
      <span dir="ltr" aria-hidden="true" className="inline-flex shrink-0">
        <CustomEndpointTile size={size} />
      </span>
    );
  }
  if (bundled) {
    return (
      // The name stands beside the tile, so a screen reader must not read it twice.
      <span dir="ltr" aria-hidden="true" className="inline-flex shrink-0">
        {asTile(bundled, size, bundledFit(agentId(slug) ?? slug))}
      </span>
    );
  }
  const logo = loaded?.slug === slug ? loaded.logo : undefined;
  // Until the fetch settles, hold the space so the row does not shift.
  if (logo === undefined) {
    return <span className="inline-flex shrink-0" style={{ width: size, height: size }} />;
  }
  if (logo) {
    return (
      <span dir="ltr" className="inline-flex shrink-0" style={{ width: size, height: size }}>
        <span
          className={cn(
            "flex size-full overflow-hidden",
            logo.mono ? "bg-black" : "bg-white",
          )}
          style={{ boxShadow: AVATAR_RING }}
        >
          {logo.mono ? (
            <span
              className="size-full bg-white"
              style={{
                transform: fitTransform(logo.fit),
                maskImage: `url(${logo.url})`,
                maskSize: "contain",
                maskRepeat: "no-repeat",
                maskPosition: "center",
              }}
            />
          ) : (
            <img
              src={logo.url}
              alt=""
              width={size}
              height={size}
              decoding="async"
              className="size-full object-contain"
              style={{ transform: fitTransform(logo.fit) }}
            />
          )}
        </span>
      </span>
    );
  }
  // A local agent with no known mark still gets its own tile: its initial.
  const agent = agentId(slug);
  if (agent) {
    return (
      <span
        dir="ltr"
        aria-hidden="true"
        className="inline-flex shrink-0 items-center justify-center bg-muted font-semibold text-muted-foreground uppercase"
        style={{ width: size, height: size, fontSize: size * 0.6, boxShadow: AVATAR_RING }}
      >
        {agent[0]}
      </span>
    );
  }
  return (
    <span
      dir="ltr"
      className="inline-flex shrink-0 items-center justify-center bg-muted text-muted-foreground"
      style={{ width: size, height: size, boxShadow: AVATAR_RING }}
    >
      <Plug style={{ width: size * 0.8, height: size * 0.8 }} aria-hidden="true" />
    </span>
  );
}

/** The logos of the CLIs in a list of copies or offers, one for each CLI. */
export function CliLogos({ of }: { of: Array<{ slug: string; cli: string }> }) {
  const clis = [...new Map(of.map(({ slug, cli }) => [slug, cli]))];
  return (
    <span className="flex shrink-0 items-center gap-1">
      {clis.map(([slug, cli]) => (
        <span key={slug} title={cli} className="flex">
          <ProviderLogo slug={slug} size={16} />
        </span>
      ))}
      <span className="sr-only">{clis.map(([, cli]) => cli).join(", ")}</span>
    </span>
  );
}

interface TileProps {
  as?: string;
  style?: React.CSSProperties;
  iconClassName?: string;
  iconStyle?: React.CSSProperties;
}

/**
 * Finish a bundled avatar. It draws as a span, because its default div is not
 * valid inside a message's paragraph. The inline icon size and the `text-*`
 * class opt the mark out of the select and segment rules that resize every
 * bare <svg>, and the ring keeps a black or white tile visible in both themes.
 */
function asTile(avatar: React.ReactNode, size: number, fit: LogoFit): React.ReactNode {
  return React.isValidElement<TileProps>(avatar)
    ? React.cloneElement(avatar, {
        as: "span",
        style: { borderRadius: 0, boxShadow: AVATAR_RING },
        iconClassName: "text-inherit",
        iconStyle: { width: size, height: size, transform: fitTransform(fit) },
      })
    : avatar;
}

// The Mac's own agent CLIs (SKY-1293) that have no company slug, and the ACP
// registry agents, which reach here as `acp:<registry id>`.
const HOST_AGENTS = new Set([
  "claude-code",
  "codex-cli",
  "antigravity",
  "kiro",
  "copilot",
  "opencode",
  "pi",
  "muse",
  "fx",
]);

/** The local agent id a slug names (`acp:` removed), or null for a model lab. */
function agentId(slug: string): string | null {
  if (slug.startsWith("acp:")) return slug.slice(4) || null;
  return HOST_AGENTS.has(slug) ? slug : null;
}

/** Return the agent's own mark for a local CLI or ACP registry agent, else null. */
function renderAgent(slug: string, size: number): React.ReactNode {
  switch (agentId(slug)) {
    case "claude-code":
      return <ClaudeCode.Avatar size={size} />;
    case "codex-cli":
      // The bundled avatar draws a white mark on white, so the tile takes the color mark.
      return (
        <IconAvatar
          Icon={Codex.Color}
          aria-label={Codex.title}
          size={size}
          background="#fff"
          iconMultiple={0.8}
        />
      );
    case "antigravity":
      return (
        <IconAvatar
          Icon={Antigravity.Color}
          aria-label={Antigravity.title}
          size={size}
          background="#fff"
          iconMultiple={0.7}
        />
      );
    case "opencode":
      return <OpenCode.Avatar size={size} />;
    case "kiro":
      return <Kiro.Avatar size={size} />;
    case "copilot":
      return <GithubCopilot.Avatar size={size} />;
    case "amp-acp":
      return <Amp.Avatar size={size} />;
    case "cline":
      return <Cline.Avatar size={size} />;
    case "codebuddy-code":
      return <CodeBuddy.Avatar size={size} />;
    case "cortex-code":
      return <Snowflake.Avatar size={size} />;
    case "cursor":
      return <Cursor.Avatar size={size} />;
    case "gemini":
      return <Gemini.Avatar size={size} />;
    case "deepagents":
      return <LangChain.Avatar size={size} />;
    case "devin":
      return <Devin.Avatar size={size} />;
    case "glm-acp-agent":
      return <ZAI.Avatar size={size} />;
    case "goose":
      return <Goose.Avatar size={size} />;
    case "grok-build":
      return <Grok.Avatar size={size} />;
    case "junie":
      return <Junie.Avatar size={size} />;
    case "kilo":
      return <KiloCode.Avatar size={size} />;
    case "kimi":
    case "kimi-code":
      return <Kimi.Avatar size={size} />;
    case "minimax-code":
      return <Minimax.Avatar size={size} />;
    case "mistral-vibe":
      return <Mistral.Avatar size={size} />;
    case "qoder":
      return <Qoder.Avatar size={size} />;
    case "qwen-code":
      return <Qwen.Avatar size={size} />;
    case "fx":
      return <Fx.Avatar size={size} />;
    case "pi":
      return <Pi.Avatar size={size} />;
    case "muse":
    case "muse-code":
      return <Meta.Avatar size={size} />;
    case "bob":
      return <IBM.Avatar size={size} />;
    default:
      return null;
  }
}

/** The tile of the user's own endpoint, which has no brand. */
function CustomEndpointTile({ size }: { size: number }) {
  return (
    <span
      className="flex items-center justify-center bg-muted text-foreground"
      style={{ width: size, height: size, boxShadow: AVATAR_RING }}
    >
      <HardDrives style={{ width: size * 0.89, height: size * 0.89 }} />
    </span>
  );
}

/** Return the brand avatar for a known slug, or null to trigger the fallback tile. */
function renderBrand(slug: string, size: number): React.ReactNode {
  switch (slug) {
    case "openai":
      return <OpenAI.Avatar size={size} />;
    case "anthropic":
      return <Anthropic.Avatar size={size} />;
    case "google":
      return <Gemini.Avatar size={size} />;
    case "xai":
      return <XAI.Avatar size={size} />;
    case "zai":
      return <ZAI.Avatar size={size} />;
    case "deepseek":
      return <DeepSeek.Avatar size={size} />;
    case "meta":
      return <Meta.Avatar size={size} />;
    case "minimax":
      return <Minimax.Avatar size={size} />;
    case "mistral":
      return <Mistral.Avatar size={size} />;
    case "qwen":
      return <Qwen.Avatar size={size} />;
    case "groq":
      return <Groq.Avatar size={size} />;
    case "xiaomi":
      return <XiaomiMiMo.Avatar size={size} />;
    case "moonshot":
    case "moonshotai":
      return <Moonshot.Avatar size={size} />;
    case "together":
      return <Together.Avatar size={size} />;
    case "fireworks":
      return <Fireworks.Avatar size={size} />;
    case "cohere":
      return <Cohere.Avatar size={size} />;
    case "cerebras":
      return <Cerebras.Avatar size={size} />;
    case "novita":
      return <Novita.Avatar size={size} />;
    case "deepinfra":
      return <DeepInfra.Avatar size={size} />;
    case "sambanova":
      return <SambaNova.Avatar size={size} />;
    case "nebius":
      return <Nebius.Avatar size={size} />;
    case "crusoe":
      return <Crusoe.Avatar size={size} />;
    case "friendliai":
      return <Friendli.Avatar size={size} />;
    case "morph":
      return <Morph.Avatar size={size} />;
    case "openrouter":
      return <OpenRouter.Avatar size={size} />;
    case "gmi":
      return <GmiCloud.Avatar size={size} />;
    case "nvidia":
      return <Nvidia.Avatar size={size} />;
    case "stepfun":
      return <Stepfun.Avatar size={size} />;
    case "amazon":
      return <Aws.Avatar size={size} />;
    case "tencent":
      return <Tencent.Avatar size={size} />;
    case "upstage":
      return <Upstage.Avatar size={size} />;
    case "reflection":
      return <Reflection.Avatar size={size} />;
    case "thinkingmachines":
      return <ThinkingMachines.Avatar size={size} />;
    default:
      return null;
  }
}
