"use client";

import * as React from "react";

/**
 * Brand marks the bundled @lobehub/icons set lacks, drawn from the brands' own vector
 * logos: Simple Icons (CC0) paths with their official hex, or the vendor's site when
 * Simple Icons has none. Each brand exposes the same pair as a lobehub icon: a flat
 * ``Mark`` for menu rows and a round ``Avatar`` for cards, both taking ``size``.
 */

/** Size contract shared with the lobehub marks. */
interface BrandMarkProps {
  size: number;
}

/** A brand's flat mark and round avatar. */
export interface Brand {
  Mark: React.ComponentType<BrandMarkProps>;
  Avatar: React.ComponentType<BrandMarkProps>;
}

// Pale brand colours need a dark glyph on their disc; the rest take white.
const LUMINANCE_THRESHOLD = 0.4;
// Share of the disc the glyph fills; Simple Icons paths run edge to edge, so this sits
// a little under lobehub's 0.7-0.75 to keep the corners inside the circle.
const AVATAR_ICON_MULTIPLE = 0.62;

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
  viewBox,
  path,
}: {
  title: string;
  hex: string;
  viewBox: string;
  path: string;
}): Brand {
  // A black brand colour would vanish on the dark theme, so the flat mark follows the text colour.
  const markColor = hex === "#000000" ? "currentColor" : hex;
  const themed = hex === "#000000";
  // A black tile melts into the dark theme, so it takes the theme's muted color
  // and its glyph takes the text color, like the black and white provider tiles.
  const glyphColor = themed
    ? "currentColor"
    : luminance(hex) < LUMINANCE_THRESHOLD
      ? "#fff"
      : "#000";
  const Glyph = ({ size, color }: { size: number; color: string }) => (
    <svg
      width={size}
      height={size}
      viewBox={viewBox}
      fill={color}
      role="img"
      aria-label={title}
      style={{ flex: "none", lineHeight: 1 }}
    >
      <path d={path} />
    </svg>
  );
  const Mark = ({ size }: BrandMarkProps) => <Glyph size={size} color={markColor} />;
  const Avatar = ({ size }: BrandMarkProps) => (
    <span
      dir="ltr"
      className="inline-flex shrink-0 items-center justify-center rounded-full"
      style={
        themed
          ? { width: size, height: size, background: "var(--muted)", color: "var(--foreground)" }
          : { width: size, height: size, background: hex }
      }
    >
      <Glyph size={Math.round(size * AVATAR_ICON_MULTIPLE)} color={glyphColor} />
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
  /**
   * The avatar disc's colour, for a logo whose own background is part of the mark.
   * A neutral logo uses ``var(--muted)`` here and ``currentColor`` paths, so it follows the theme.
   */
  disc?: string;
}): Brand {
  const Mark = ({ size }: BrandMarkProps) => (
    <svg
      width={size}
      height={size}
      viewBox={viewBox}
      role="img"
      aria-label={title}
      style={{ flex: "none", lineHeight: 1 }}
    >
      {paths.map(([d, fill]) => (
        <path key={d} d={d} fill={fill} />
      ))}
    </svg>
  );
  const Avatar = ({ size }: BrandMarkProps) => (
    <span
      dir="ltr"
      className="inline-flex shrink-0 items-center justify-center rounded-full shadow-[inset_0_0_0_1px_rgba(0,0,0,0.08)]"
      style={{ width: size, height: size, background: disc, color: "var(--foreground)" }}
    >
      <Mark size={Math.round(size * AVATAR_ICON_MULTIPLE)} />
    </span>
  );
  Mark.displayName = `${title}.Mark`;
  Avatar.displayName = `${title}.Avatar`;
  return { Mark, Avatar };
}

/** GitLab: the tanuki (Simple Icons, CC0). */
export const GitLab = brand({
  title: "GitLab",
  hex: "#FC6D26",
  viewBox: "0 0 24 24",
  path: "m23.6004 9.5927-.0337-.0862L20.3.9814a.851.851 0 0 0-.3362-.405.8748.8748 0 0 0-.9997.0539.8748.8748 0 0 0-.29.4399l-2.2055 6.748H7.5375l-2.2057-6.748a.8573.8573 0 0 0-.29-.4412.8748.8748 0 0 0-.9997-.0537.8585.8585 0 0 0-.3362.4049L.4332 9.5015l-.0325.0862a6.0657 6.0657 0 0 0 2.0119 7.0105l.0113.0087.03.0213 4.976 3.7264 2.462 1.8633 1.4995 1.1321a1.0085 1.0085 0 0 0 1.2197 0l1.4995-1.1321 2.4619-1.8633 5.006-3.7489.0125-.01a6.0682 6.0682 0 0 0 2.0094-7.003z",
});

/** Bitbucket (Simple Icons, CC0). */
export const Bitbucket = brand({
  title: "Bitbucket",
  hex: "#0052CC",
  viewBox: "0 0 24 24",
  path: "M.778 1.213a.768.768 0 00-.768.892l3.263 19.81c.084.5.515.868 1.022.873H19.95a.772.772 0 00.77-.646l3.27-20.03a.768.768 0 00-.768-.891zM14.52 15.53H9.522L8.17 8.466h7.561z",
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
  disc: "var(--muted)",
  paths: [
    [
      "M17 50a15.51 15.51 0 1 0 31.02 0a15.51 15.51 0 1 0-31.02 0ZM21.5 50a11.01 11.01 0 1 1 22.02 0a11.01 11.01 0 1 1-22.02 0ZM51.99 50a15.51 15.51 0 1 0 31.02 0a15.51 15.51 0 1 0-31.02 0Z",
      "currentColor",
    ],
  ],
});

/**
 * Thinking Machines Lab's favicon (thinkingmachines.ai/images/apple-touch-icon.png):
 * a rounded square in a frame. The frame is the theme disc, so the mark does not
 * read as a bare "stop" square.
 */
export const ThinkingMachines = colorBrand({
  title: "Thinking Machines",
  viewBox: "16 16 148 148",
  disc: "var(--muted)",
  paths: [
    [
      "M41 31h98a10 10 0 0 1 10 10v98a10 10 0 0 1-10 10H41a10 10 0 0 1-10-10V41a10 10 0 0 1 10-10Z",
      "currentColor",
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
