"use client";

import * as React from "react";

/**
 * Brand marks the bundled @lobehub/icons set lacks, drawn from the brands' own vector
 * logos: Simple Icons (CC0) paths with their official hex, or the vendor's site when
 * Simple Icons has none. Each brand exposes the same pair as a lobehub icon: a flat
 * ``Mark`` for menu rows and a square ``Avatar`` for cards, both taking ``size``.
 */

/** Size contract shared with the lobehub marks. */
interface BrandMarkProps {
  size: number;
}

interface BrandAvatarProps extends BrandMarkProps {
  /** Draws the glyph at the full tile size with this style, as the lobehub avatars do. */
  iconStyle?: React.CSSProperties;
}

/** A brand's flat mark and square avatar. */
export interface Brand {
  Mark: React.ComponentType<BrandMarkProps>;
  Avatar: React.ComponentType<BrandAvatarProps>;
}

// Pale brand colours need a dark glyph on their disc; the rest take white.
const LUMINANCE_THRESHOLD = 0.4;
// Share of the disc the glyph fills; Simple Icons paths run edge to edge, so this sits
// a little under lobehub's 0.7-0.75 to keep the corners inside the circle.
const AVATAR_ICON_MULTIPLE = 0.62;
/** Hairline inside every brand tile, so a black or white tile stays visible in both themes. */
export const AVATAR_RING =
  "inset 0 0 0 1px color-mix(in srgb, var(--foreground) 14%, transparent)";

/** WCAG relative luminance of a ``#rrggbb`` colour. */
function luminance(hex: string): number {
  const channel = (offset: number) => {
    const c = parseInt(hex.slice(offset, offset + 2), 16) / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * channel(1) + 0.7152 * channel(3) + 0.0722 * channel(5);
}

/** Build a brand's Mark/Avatar pair from one single-colour vector path. */
function brand({
  title,
  hex,
  darkHex,
  viewBox,
  path,
}: {
  title: string;
  hex: string;
  /** The flat mark's colour on the dark theme, for a brand colour too dark to read there. */
  darkHex?: string;
  viewBox: string;
  path: string;
}): Brand {
  // A black brand colour would vanish on the dark theme, so the flat mark follows the text colour.
  const markColor = hex === "#000000" ? "currentColor" : hex;
  const glyphColor = luminance(hex) < LUMINANCE_THRESHOLD ? "#fff" : "#000";
  const Glyph = ({
    size,
    color,
    style,
  }: {
    size: number;
    color: string;
    style?: React.CSSProperties;
  }) => (
    <svg
      width={size}
      height={size}
      viewBox={viewBox}
      fill={color}
      role="img"
      aria-label={title}
      className="text-inherit"
      style={{ width: size, height: size, flex: "none", lineHeight: 1, ...style }}
    >
      <path d={path} />
    </svg>
  );
  const Mark = ({ size }: BrandMarkProps) =>
    darkHex ? (
      // The class names are static so Tailwind keeps them; the colours come in as variables.
      <span
        className="inline-flex text-[var(--brand-light)] dark:text-[var(--brand-dark)]"
        style={{ "--brand-light": hex, "--brand-dark": darkHex } as React.CSSProperties}
      >
        <Glyph size={size} color="currentColor" />
      </span>
    ) : (
      <Glyph size={size} color={markColor} />
    );
  const Avatar = ({ size, iconStyle }: BrandAvatarProps) => (
    <span
      dir="ltr"
      className="inline-flex shrink-0 items-center justify-center"
      style={{ width: size, height: size, background: hex, boxShadow: AVATAR_RING }}
    >
      <Glyph
        size={iconStyle ? size : Math.round(size * AVATAR_ICON_MULTIPLE)}
        color={glyphColor}
        style={iconStyle}
      />
    </span>
  );
  Mark.displayName = `${title}.Mark`;
  Avatar.displayName = `${title}.Avatar`;
  return { Mark, Avatar };
}

/**
 * Build a brand's Mark/Avatar pair from a full-colour logo the single-colour ``brand``
 * builder cannot draw: the logo itself as the mark, and on a white disc as the avatar.
 */
function colorBrand({
  title,
  viewBox,
  paths,
  disc = "#fff",
}: {
  title: string;
  viewBox: string;
  paths: ReadonlyArray<readonly [d: string, fill: string]>;
  /** The avatar disc's colour, for a logo whose own background is part of the mark. */
  disc?: string;
}): Brand {
  const Mark = ({ size, iconStyle }: BrandAvatarProps) => (
    <svg
      width={size}
      height={size}
      viewBox={viewBox}
      role="img"
      aria-label={title}
      className="text-inherit"
      style={{ width: size, height: size, flex: "none", lineHeight: 1, ...iconStyle }}
    >
      {paths.map(([d, fill]) => (
        <path key={d} d={d} fill={fill} />
      ))}
    </svg>
  );
  const Avatar = ({ size, iconStyle }: BrandAvatarProps) => (
    <span
      dir="ltr"
      className="inline-flex shrink-0 items-center justify-center"
      style={{ width: size, height: size, background: disc, boxShadow: AVATAR_RING }}
    >
      <Mark size={iconStyle ? size : Math.round(size * AVATAR_ICON_MULTIPLE)} iconStyle={iconStyle} />
    </span>
  );
  Mark.displayName = `${title}.Mark`;
  Avatar.displayName = `${title}.Avatar`;
  return { Mark, Avatar };
}

/** GitLab: the four-tone tanuki from GitLab's own site (via svgl), so it matches the official logo. */
export const GitLab = colorBrand({
  title: "GitLab",
  viewBox: "0 0 32 32",
  paths: [
    [
      "m31.46 12.78-.04-.12-4.35-11.35A1.14 1.14 0 0 0 25.94.6c-.24 0-.47.1-.66.24-.19.15-.33.36-.39.6l-2.94 9h-11.9l-2.94-9A1.14 1.14 0 0 0 6.07.58a1.15 1.15 0 0 0-1.14.72L.58 12.68l-.05.11a8.1 8.1 0 0 0 2.68 9.34l.02.01.04.03 6.63 4.97 3.28 2.48 2 1.52a1.35 1.35 0 0 0 1.62 0l2-1.52 3.28-2.48 6.67-5h.02a8.09 8.09 0 0 0 2.7-9.36Z",
      "#E24329",
    ],
    [
      "m31.46 12.78-.04-.12a14.75 14.75 0 0 0-5.86 2.64l-9.55 7.24 6.09 4.6 6.67-5h.02a8.09 8.09 0 0 0 2.67-9.36Z",
      "#FC6D26",
    ],
    [
      "m9.9 27.14 3.28 2.48 2 1.52a1.35 1.35 0 0 0 1.62 0l2-1.52 3.28-2.48-6.1-4.6-6.07 4.6Z",
      "#FCA326",
    ],
    [
      "M6.44 15.3a14.71 14.71 0 0 0-5.86-2.63l-.05.12a8.1 8.1 0 0 0 2.68 9.34l.02.01.04.03 6.63 4.97 6.1-4.6-9.56-7.24Z",
      "#FC6D26",
    ],
  ],
});

/** GMI Cloud: the symbol from the wordmark on gmicloud.ai, white on black like its favicon. */
export const GmiCloud = brand({
  title: "GMI Cloud",
  hex: "#000000",
  viewBox: "0 -11.7 256.22 256.22",
  path: "M123.292 132.486h-33.1c-2.644 0-4.808-2.395-4.808-5.363v-21.436c0-2.95 2.148-5.363 4.809-5.363h33.099c2.645 0 4.808-2.395 4.808-5.363V73.525c0-2.95 2.147-5.363 4.808-5.363h33.099c2.646 0 4.809-2.395 4.809-5.363V41.363c0-2.95-2.148-5.363-4.809-5.363H90.208c-2.645 0-4.808 2.395-4.808 5.363V62.8c0 2.95-2.147 5.363-4.808 5.363h-33.1c-2.645 0-4.808 2.395-4.808 5.363v21.436c0 2.95-2.147 5.363-4.808 5.363H4.808c-2.645 0-4.808 2.395-4.808 5.363v21.436c0 2.95 2.147 5.363 4.808 5.363h33.1c2.645 0 4.808 2.395 4.808 5.363v21.436c0 2.95 2.147 5.363 4.808 5.363h33.099c2.645 0 4.808 2.395 4.808 5.363v21.436c0 2.95 2.148 5.363 4.809 5.363h75.798c2.646 0 4.809-2.395 4.809-5.363v-21.436c0-2.95-2.148-5.363-4.809-5.363H132.94c-2.646 0-4.809-2.395-4.809-5.363v-21.436c0-2.95-2.147-5.363-4.808-5.363zM251.408 100.341c2.646 0 4.809 2.395 4.809 5.363v21.436c0 2.95-2.148 5.363-4.809 5.363H218.31c-2.646 0-4.809 2.395-4.809 5.363v21.436c0 2.95-2.147 5.363-4.808 5.363h-33.099c-2.645 0-4.808-2.395-4.808-5.363v-53.58c0-2.951 2.147-5.364 4.808-5.364h75.799z",
});

/** Reflection AI's ring-and-dot mark, from the vendor's own favicon (reflection.ai/icon.svg). */
export const Reflection = colorBrand({
  title: "Reflection AI",
  viewBox: "14 14 72 72",
  paths: [
    [
      "M17 50a15.51 15.51 0 1 0 31.02 0a15.51 15.51 0 1 0-31.02 0ZM21.5 50a11.01 11.01 0 1 1 22.02 0a11.01 11.01 0 1 1-22.02 0ZM51.99 50a15.51 15.51 0 1 0 31.02 0a15.51 15.51 0 1 0-31.02 0Z",
      "#000",
    ],
  ],
});

/**
 * Thinking Machines Lab's favicon (thinkingmachines.ai/images/apple-touch-icon.png):
 * a black rounded square in a white frame.
 */
export const ThinkingMachines = colorBrand({
  title: "Thinking Machines",
  viewBox: "16 16 148 148",
  paths: [
    [
      "M41 31h98a10 10 0 0 1 10 10v98a10 10 0 0 1-10 10H41a10 10 0 0 1-10-10V41a10 10 0 0 1 10-10Z",
      "#000",
    ],
  ],
});

/** fx: the mark from T3 Code's fx provider (MIT, T3 Tools Inc.). */
export const Fx = brand({
  title: "fx",
  hex: "#000000",
  viewBox: "166.241 0 155.861 156",
  path: "M237.89 0C243.18 0 249.38 1.42 253.03 3.07L255.09 4.01L250.08 18.63L247.68 17.75C244.9 16.72 241.94 15.8 238.49 15.8C234.98 15.8 232.79 16.56 231.08 18.32C229.23 20.23 227.63 23.64 226.23 29.76L226.23 29.76L226.23 29.76L225.14 34.85H241.67L260.43 34.95L260.69 34.95L260.84 35.17L278.85 61.63L296.74 34.95H320.87L291.68 76.74L322.1 119.75H299.33L299.18 119.55L241.14 40.48L239.35 49.4H222.07L205.69 127.21C203.93 135.71 201.19 142.84 196.78 147.87C192.27 153.01 186.2 155.75 178.34 155.75C174.18 155.75 170.75 155.11 167.91 154.11L166.24 153.52V137.18L166.9 137.4L169.53 138.28C172.18 139.16 174.41 139.8 177.14 139.8C178.53 139.8 179.7 139.53 180.73 138.98C181.76 138.43 182.68 137.6 183.52 136.44C185.3 133.99 186.72 130.13 187.9 124.67L203.76 49.4H189.87L191.76 39.44L192.04 39.35L206.82 34.47L208.15 28.64C210.52 18.21 213.77 10.94 218.71 6.32C223.74 1.61 230.13 0 237.89 0ZM273.99 99.08L260.07 120.25H234.54L261 82.02L273.99 99.08Z",
});

/** Pi: the mark from T3 Code's Pi provider (MIT, T3 Tools Inc.); the inner square winds the other way, so it stays a hole. */
export const Pi = brand({
  title: "Pi",
  hex: "#000000",
  viewBox: "165.29 165.29 469.43 469.43",
  path: "M165.29 165.29H517.36V400H400V517.36H282.65V634.72H165.29ZM282.65 282.65V400H400V282.65ZM517.36 400H634.72V634.72H517.36Z",
});

/** Linear: the official mark from linear.app's brand assets (via svgl). */
export const Linear = brand({
  title: "Linear",
  hex: "#5E6AD2",
  viewBox: "0 0 100 100",
  path: "M1.225 61.523c-.222-.949.908-1.546 1.597-.857l36.512 36.512c.69.69.092 1.82-.857 1.597-18.425-4.323-32.93-18.827-37.252-37.252ZM.002 46.889a.99.99 0 0 0 .29.76L52.35 99.71c.201.2.478.307.76.29 2.37-.149 4.695-.46 6.963-.927.765-.157 1.03-1.096.478-1.648L2.576 39.448c-.552-.551-1.491-.286-1.648.479a50.067 50.067 0 0 0-.926 6.962ZM4.21 29.705a.988.988 0 0 0 .208 1.1l64.776 64.776c.289.29.726.375 1.1.208a49.908 49.908 0 0 0 5.185-2.684.981.981 0 0 0 .183-1.54L8.436 24.336a.981.981 0 0 0-1.541.183 49.896 49.896 0 0 0-2.684 5.185Zm8.448-11.631a.986.986 0 0 1-.045-1.354C21.78 6.46 35.111 0 49.952 0 77.592 0 100 22.407 100 50.048c0 14.84-6.46 28.172-16.72 37.338a.986.986 0 0 1-1.354-.045L12.659 18.074Z",
});

/** Stripe: the current mark, a white slab on the blurple tile, from stripe.com's own favicon. */
export const Stripe = colorBrand({
  title: "Stripe",
  viewBox: "0 0 512 512",
  disc: "#533AFD",
  paths: [
    [
      "M64 0h384a64 64 0 0 1 64 64v384a64 64 0 0 1-64 64H64a64 64 0 0 1-64-64V64A64 64 0 0 1 64 0Z",
      "#533AFD",
    ],
    ["M120 392 392 334.317V120L120 178.357Z", "#fff"],
  ],
});

/** Kaggle: the "k" icon (Simple Icons 5.0, CC0); the current set has only the wordmark, which is unreadable at 14px. */
export const Kaggle = brand({
  title: "Kaggle",
  hex: "#20BEFF",
  viewBox: "0 0 24 24",
  path: "M18.825 23.859c-.022.092-.117.141-.281.141h-3.139c-.187 0-.351-.082-.492-.248l-5.178-6.589-1.448 1.374v5.111c0 .235-.117.352-.351.352H5.505c-.236 0-.354-.117-.354-.352V.353c0-.233.118-.353.354-.353h2.431c.234 0 .351.12.351.353v14.343l6.203-6.272c.165-.165.33-.246.495-.246h3.239c.144 0 .236.06.285.18.046.149.034.255-.036.315l-6.555 6.344 6.836 8.507c.095.104.117.208.07.358",
});

/** Sentry: the mark (Simple Icons, CC0), white on the dark theme like Sentry's own dark logo. */
export const Sentry = brand({
  title: "Sentry",
  hex: "#362D59",
  darkHex: "#FFFFFF",
  viewBox: "0 0 24 24",
  path: "M13.91 2.505c-.873-1.448-2.972-1.448-3.844 0L6.904 7.92a15.478 15.478 0 0 1 8.53 12.811h-2.221A13.301 13.301 0 0 0 5.784 9.814l-2.926 5.06a7.65 7.65 0 0 1 4.435 5.848H2.194a.365.365 0 0 1-.298-.534l1.413-2.402a5.16 5.16 0 0 0-1.614-.913L.296 19.275a2.182 2.182 0 0 0 .812 2.999 2.24 2.24 0 0 0 1.086.288h6.983a9.322 9.322 0 0 0-3.845-8.318l1.11-1.922a11.47 11.47 0 0 1 4.95 10.24h5.915a17.242 17.242 0 0 0-7.885-15.28l2.244-3.845a.37.37 0 0 1 .504-.13c.255.14 9.75 16.708 9.928 16.9a.365.365 0 0 1-.327.543h-2.287c.029.612.029 1.223 0 1.831h2.297a2.206 2.206 0 0 0 1.922-3.31z",
});

/** Supabase: the bolt (Simple Icons, CC0). */
export const Supabase = brand({
  title: "Supabase",
  hex: "#3ECF8E",
  viewBox: "0 0 24 24",
  path: "M11.9 1.036c-.015-.986-1.26-1.41-1.874-.637L.764 12.05C-.33 13.427.65 15.455 2.409 15.455h9.579l.113 7.51c.014.985 1.259 1.408 1.873.636l9.262-11.653c1.093-1.375.113-3.403-1.645-3.403h-9.642z",
});

/** BigQuery: the mark (Simple Icons, CC0). */
export const BigQuery = brand({
  title: "Google BigQuery",
  hex: "#669DF6",
  viewBox: "0 0 24 24",
  path: "M5.676 10.595h2.052v5.244a5.892 5.892 0 0 1-2.052-2.088v-3.156zm18.179 10.836a.504.504 0 0 1 0 .708l-1.716 1.716a.504.504 0 0 1-.708 0l-4.248-4.248a.206.206 0 0 1-.007-.007c-.02-.02-.028-.045-.043-.066a10.736 10.736 0 0 1-6.334 2.065C4.835 21.599 0 16.764 0 10.799S4.835 0 10.8 0s10.799 4.835 10.799 10.8c0 2.369-.772 4.553-2.066 6.333.025.017.052.028.074.05l4.248 4.248zm-5.028-10.632a8.015 8.015 0 1 0-8.028 8.028h.024a8.016 8.016 0 0 0 8.004-8.028zm-4.86 4.98a6.002 6.002 0 0 0 2.04-2.184v-1.764h-2.04v3.948zm-4.5.948c.442.057.887.08 1.332.072.4.025.8.025 1.2 0V7.692H9.468v9.035z",
});

/** Google Drive: the full-colour triangle, so it reads as Drive at 14px. */
export const GoogleDrive = colorBrand({
  title: "Google Drive",
  viewBox: "0 0 87.3 78",
  paths: [
    [
      "m6.6 66.85 3.85 6.65c.8 1.4 1.95 2.5 3.3 3.3l13.75-23.8h-27.5c0 1.55.4 3.1 1.2 4.5z",
      "#0066DA",
    ],
    [
      "m43.65 25-13.75-23.8c-1.35.8-2.5 1.9-3.3 3.3l-25.4 44a9.06 9.06 0 0 0-1.2 4.5h27.5z",
      "#00AC47",
    ],
    [
      "m73.55 76.8c1.35-.8 2.5-1.9 3.3-3.3l1.6-2.75 7.65-13.25c.8-1.4 1.2-2.95 1.2-4.5h-27.502l5.852 11.5z",
      "#EA4335",
    ],
    ["m43.65 25 13.75-23.8c-1.35-.8-2.9-1.2-4.5-1.2h-18.5c-1.6 0-3.15.45-4.5 1.2z", "#00832D"],
    ["m59.8 53h-32.3l-13.75 23.8c1.35.8 2.9 1.2 4.5 1.2h50.8c1.6 0 3.15-.45 4.5-1.2z", "#2684FC"],
    [
      "m73.4 26.5-12.7-22c-.8-1.4-1.95-2.5-3.3-3.3l-13.75 23.8 16.15 28h27.45c0-1.55-.4-3.1-1.2-4.5z",
      "#FFBA00",
    ],
  ],
});

/** Firecrawl: the official flame from firecrawl.dev's brand assets (via svgl). */
export const Firecrawl = colorBrand({
  title: "Firecrawl",
  viewBox: "0 0 50 72",
  paths: [
    [
      "M41.715 23.193c-2.762.82-4.844 2.675-6.37 4.69-.327.432-1.01.107-.88-.423 2.92-12.007-.937-21.986-12.961-26.898a.803.803 0 0 0-1.085.937c5.47 21.961-17.537 20.109-14.63 45.005.05.427-.43.72-.78.47-1.09-.782-2.307-2.415-3.142-3.562a.502.502 0 0 0-.887.16c-.665 2.404-.98 4.67-.98 6.92 0 8.749 4.497 16.45 11.304 20.915.39.255.89-.11.758-.557a13.5 13.5 0 0 1-.563-3.697c0-.788.05-1.593.173-2.343.285-1.885.94-3.68 2.04-5.314 3.772-5.663 11.334-11.132 10.127-18.56-.078-.47.477-.78.827-.457 5.328 4.868 6.383 11.415 5.508 17.287-.075.51.564.782.887.382a11.6 11.6 0 0 1 2.892-2.587c.27-.168.63-.04.733.26.602 1.752 1.497 3.397 2.342 5.042a13.46 13.46 0 0 1 .905 9.982.502.502 0 0 0 .755.57C45.5 66.95 50 59.248 50 50.494c0-3.043-.532-6.025-1.54-8.82-2.112-5.862-7.472-10.264-6.117-17.904.065-.365-.273-.682-.628-.577",
      "#FA5D19",
    ],
  ],
});
