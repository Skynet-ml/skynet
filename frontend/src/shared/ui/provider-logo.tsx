"use client";

import * as React from "react";
import {
  Amp,
  Aws,
  Anthropic,
  Antigravity,
  Cerebras,
  Cline,
  CodeBuddy,
  Cohere,
  Crusoe,
  DeepInfra,
  DeepSeek,
  Devin,
  Fireworks,
  Friendli,
  Gemini,
  GithubCopilot,
  Goose,
  IconAvatar,
  Grok,
  IBM,
  Groq,
  Junie,
  KiloCode,
  Kimi,
  Kiro,
  LangChain,
  Meta,
  Minimax,
  Mistral,
  Moonshot,
  Morph,
  Nebius,
  Novita,
  Nvidia,
  OpenAI,
  OpenCode,
  OpenRouter,
  Qoder,
  Qwen,
  SambaNova,
  Snowflake,
  Stepfun,
  Tencent,
  Together,
  Upstage,
  XAI,
  XiaomiMiMo,
  ZAI,
} from "@lobehub/icons";
import { getRuntimeEnv } from "@/shared/lib/runtime-env";
import { Fx, GmiCloud, Pi, Reflection, ThinkingMachines } from "@/shared/ui/brand-marks";
import { Plug } from "@/shared/ui/icons";

type LoadedLogo = { url: string; mono: boolean } | null;

// A brand tile that is plain black or white melts into one theme and glares on
// the other. Such a tile takes the theme's muted color, and a black or white
// mark takes the text color, so both follow light and dark mode.
const THEME_TILE = { background: "var(--muted)", color: "var(--foreground)" } as const;
// For a tile whose mark has its own brand colors: only the tile follows the theme.
const THEME_BACKGROUND = { background: "var(--muted)" } as const;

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
        const blob = new Blob([svg], { type: "image/svg+xml" });
        return { url: URL.createObjectURL(blob), mono: /<svg data-tone="mono"/.test(svg) };
      })
      .catch(() => null);
    logoRequests.set(slug, request);
  }
  return request;
}

/**
 * Brand mark for a model lab or BYOK provider slug.
 *
 * The backend serves the provider's current icon from the LobeHub icon set
 * (`/models/logos/{slug}`), so a redrawn logo appears without a deploy. Each
 * lab has one file for both themes: a full-color mark shows as is, and a
 * one-color mark is a mask painted in the text color. When the fetch fails,
 * the slug maps onto its bundled @lobehub/icons avatar or a local brand mark.
 * An ACP registry agent (`acp:<id>`) shows its bundled mark when there is one,
 * else the icon its registry entry names.
 * A black or white avatar tile follows the theme (``THEME_TILE``).
 * An unknown slug (a custom endpoint) falls back to a neutral plug tile, so
 * the row still reads as a connection. `dir="ltr"` keeps the mark upright
 * under RTL.
 */
export function ProviderLogo({ slug, size = 28 }: { slug: string; size?: number }) {
  const [loaded, setLoaded] = React.useState<{ slug: string; logo: LoadedLogo } | null>(null);
  // An ACP agent with a bundled color mark keeps it; the others get the
  // one-color icon from their registry entry, which the backend serves.
  const bundledAgent = slug.startsWith("acp:") ? renderAgent(slug, size) : null;
  const hasBundledAgent = bundledAgent !== null;

  React.useEffect(() => {
    if (hasBundledAgent) return;
    let cancelled = false;
    void loadLogo(slug).then((logo) => {
      if (!cancelled) setLoaded({ slug, logo });
    });
    return () => {
      cancelled = true;
    };
  }, [slug, hasBundledAgent]);

  if (bundledAgent) {
    return (
      <span dir="ltr" className="inline-flex shrink-0">
        {asSpan(bundledAgent)}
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
        {logo.mono ? (
          <span
            className="size-full bg-current"
            style={{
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
          />
        )}
      </span>
    );
  }
  const brand = renderBrand(slug, size) ?? renderAgent(slug, size);
  if (brand) {
    return (
      <span dir="ltr" className="inline-flex shrink-0">
        {asSpan(brand)}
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
        className="inline-flex shrink-0 items-center justify-center rounded-md bg-muted font-semibold text-muted-foreground uppercase"
        style={{ width: size, height: size, fontSize: size * 0.5 }}
      >
        {agent[0]}
      </span>
    );
  }
  return (
    <span
      dir="ltr"
      className="inline-flex shrink-0 items-center justify-center rounded-md bg-muted text-muted-foreground"
      style={{ width: size, height: size }}
    >
      <Plug style={{ width: size * 0.5, height: size * 0.5 }} aria-hidden="true" />
    </span>
  );
}

/** Draw an avatar as a span: its default div is not valid inside a message's paragraph. */
function asSpan(avatar: React.ReactNode): React.ReactNode {
  return React.isValidElement<{ as?: string }>(avatar)
    ? React.cloneElement(avatar, { as: "span" })
    : avatar;
}

// The Mac's own agent CLIs (SKY-1293) that have no company slug, and the ACP
// registry agents, which reach here as `acp:<registry id>`.
const HOST_AGENTS = new Set(["antigravity", "kiro", "copilot", "opencode", "pi", "muse", "fx"]);

/** The local agent id a slug names (`acp:` removed), or null for a model lab. */
function agentId(slug: string): string | null {
  if (slug.startsWith("acp:")) return slug.slice(4) || null;
  return HOST_AGENTS.has(slug) ? slug : null;
}

/** Return the agent's own mark for a local CLI or ACP registry agent, else null. */
function renderAgent(slug: string, size: number): React.ReactNode {
  switch (agentId(slug)) {
    case "antigravity":
      return <Antigravity.Avatar size={size} {...THEME_BACKGROUND} />;
    case "opencode":
      return <OpenCode.Avatar size={size} {...THEME_TILE} />;
    case "kiro":
      return <Kiro.Avatar size={size} />;
    case "copilot":
      return <GithubCopilot.Avatar size={size} {...THEME_TILE} />;
    case "amp-acp":
      return <Amp.Avatar size={size} {...THEME_BACKGROUND} />;
    case "cline":
      return <Cline.Avatar size={size} {...THEME_TILE} />;
    case "codebuddy-code":
      return <CodeBuddy.Avatar size={size} />;
    case "cortex-code":
      return <Snowflake.Avatar size={size} />;
    case "deepagents":
      return <LangChain.Avatar size={size} {...THEME_BACKGROUND} />;
    case "devin":
      return <Devin.Avatar size={size} {...THEME_BACKGROUND} />;
    case "glm-acp-agent":
      return <ZAI.Avatar size={size} {...THEME_TILE} />;
    case "goose":
      return <Goose.Avatar size={size} {...THEME_TILE} />;
    case "grok-build":
      return <Grok.Avatar size={size} {...THEME_TILE} />;
    case "junie":
      return <Junie.Avatar size={size} {...THEME_BACKGROUND} />;
    case "kilo":
      return <KiloCode.Avatar size={size} />;
    case "kimi":
    case "kimi-code":
      // Kimi's color mark has a white K, so the theme tile uses its one-color mark.
      return <IconAvatar Icon={Kimi} aria-label={Kimi.title} size={size} {...THEME_TILE} />;
    case "minimax-code":
      return <Minimax.Avatar size={size} />;
    case "mistral-vibe":
      return <Mistral.Avatar size={size} />;
    case "qoder":
      return <Qoder.Avatar size={size} {...THEME_TILE} />;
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

/** Return the brand avatar for a known slug, or null to trigger the fallback tile. */
function renderBrand(slug: string, size: number): React.ReactNode {
  switch (slug) {
    case "openai":
      return <OpenAI.Avatar size={size} {...THEME_TILE} />;
    case "anthropic":
      return <Anthropic.Avatar size={size} {...THEME_TILE} />;
    case "google":
      return <Gemini.Avatar size={size} {...THEME_BACKGROUND} />;
    case "xai":
      return <XAI.Avatar size={size} {...THEME_TILE} />;
    case "zai":
      return <ZAI.Avatar size={size} {...THEME_TILE} />;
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
      return <XiaomiMiMo.Avatar size={size} {...THEME_TILE} />;
    case "moonshot":
    case "moonshotai":
      return <Moonshot.Avatar size={size} {...THEME_TILE} />;
    case "together":
      return <Together.Avatar size={size} {...THEME_BACKGROUND} />;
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
      return <Crusoe.Avatar size={size} {...THEME_BACKGROUND} />;
    case "friendliai":
      return <Friendli.Avatar size={size} {...THEME_TILE} />;
    case "morph":
      return <Morph.Avatar size={size} {...THEME_BACKGROUND} />;
    case "openrouter":
      return <OpenRouter.Avatar size={size} />;
    case "gmi":
      return <GmiCloud.Avatar size={size} />;
    case "nvidia":
      return <Nvidia.Avatar size={size} />;
    case "stepfun":
      return <Stepfun.Avatar size={size} />;
    case "amazon":
      return <Aws.Avatar size={size} {...THEME_TILE} />;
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
