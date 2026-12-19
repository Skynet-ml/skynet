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

/** Linear: the mark (Simple Icons, CC0). */
export const Linear = brand({
  title: "Linear",
  hex: "#5E6AD2",
  viewBox: "0 0 24 24",
  path: "M2.886 4.18A11.982 11.982 0 0 1 11.99 0C18.624 0 24 5.376 24 12.009c0 3.64-1.62 6.903-4.18 9.105L2.887 4.18ZM1.817 5.626l16.556 16.556c-.524.33-1.075.62-1.65.866L.951 7.277c.247-.575.537-1.126.866-1.65ZM.322 9.163l14.515 14.515c-.71.172-1.443.282-2.195.322L0 11.358a12 12 0 0 1 .322-2.195Zm-.17 4.862 9.823 9.824a12.02 12.02 0 0 1-9.824-9.824Z",
});

/** Stripe: the S (Simple Icons, CC0). */
export const Stripe = brand({
  title: "Stripe",
  hex: "#635BFF",
  viewBox: "0 0 24 24",
  path: "M13.976 9.15c-2.172-.806-3.356-1.426-3.356-2.409 0-.831.683-1.305 1.901-1.305 2.227 0 4.515.858 6.09 1.631l.89-5.494C18.252.975 15.697 0 12.165 0 9.667 0 7.589.654 6.104 1.872 4.56 3.147 3.757 4.992 3.757 7.218c0 4.039 2.467 5.76 6.476 7.219 2.585.92 3.445 1.574 3.445 2.583 0 .98-.84 1.545-2.354 1.545-1.875 0-4.965-.921-6.99-2.109l-.9 5.555C5.175 22.99 8.385 24 11.714 24c2.641 0 4.843-.624 6.328-1.813 1.664-1.305 2.525-3.236 2.525-5.732 0-4.128-2.524-5.851-6.594-7.305h.003z",
});

/** Kaggle: the k (Simple Icons, CC0). */
export const Kaggle = brand({
  title: "Kaggle",
  hex: "#20BEFF",
  viewBox: "0 0 24 24",
  path: "M.1025 7.3475c-.0681 0-.1022.0341-.1022.102v6.752c0 .0681.034.1022.1022.1022h.7049c.068 0 .1022-.034.1022-.1023v-1.481l.4187-.3985 1.5016 1.91c.041.0477.0884.0716.143.0716h.9091c.0476 0 .0748-.0135.0817-.0407.0135-.041.0066-.075-.0206-.1023l-1.9816-2.4618 1.9002-1.8384c.0204-.0205.0237-.051.01-.092-.0137-.0339-.0408-.051-.0816-.051h-.9398c-.0477 0-.0953.024-.143.0716L.9096 11.607V7.4496c0-.0679-.0342-.102-.1022-.102zm18.0417 0c-.068 0-.102.0341-.102.102v6.752c0 .0681.034.102.102.102h.705c.068 0 .102-.034.102-.102v-6.752c0-.068-.034-.102-.102-.102zM5.961 9.6254c-.5653 0-1.11.1806-1.6343.5415-.0545.0545-.0648.102-.0307.143l.3676.5208c.0272.0477.0717.0545.133.0204.3948-.2722.783-.4086 1.1644-.4086.2927 0 .5158.0886.669.2656.1532.1771.2197.3917.1992.6436-.6606.0681-1.1545.1495-1.4813.245-.8308.2383-1.2461.6913-1.2461 1.3586 0 .4222.1533.7695.4598 1.0419.3132.2654.6845.3982 1.1134.3982.4698 0 .8545-.1125 1.1542-.3372v.1432c0 .0682.0374.102.1123.102h.7048c.068 0 .102-.0338.102-.102V11.372c0-.6604-.2245-1.1406-.6739-1.4403-.3065-.2043-.6776-.3063-1.1134-.3063zm4.3225 0c-.6742 0-1.195.2622-1.5627.7865-.3133.4359-.4699.9671-.4699 1.5936 0 .6604.1634 1.2087.4903 1.6444.3744.4972.892.7455 1.5526.7455.5313 0 .9567-.1327 1.2768-.3982v.531c0 .858-.4122 1.287-1.236 1.287-.361 0-.732-.1907-1.1132-.572a.098.098 0 00-.0716-.0306c-.034 0-.0613.0102-.0817.0307l-.4802.48c-.0408.0613-.0375.1124.0103.1532.1361.1157.2554.2129.3576.2911.102.0783.1905.1413.2656.189.354.1975.7284.2961 1.1235.2961.6808 0 1.207-.1925 1.5781-.577.3711-.3848.5567-.9484.5567-1.6903V9.8196c0-.068-.034-.102-.102-.102h-.705c-.0682 0-.1021.034-.1021.102v.2043c-.3471-.2657-.7763-.3985-1.287-.3985zm4.8021 0c-.6742 0-1.195.2622-1.5627.7865-.3132.4359-.4699.9671-.4699 1.5936 0 .6604.1633 1.2087.4903 1.6444.3744.4972.892.7455 1.5526.7455.5311 0 .9566-.1327 1.2768-.3982v.531c0 .858-.4122 1.287-1.236 1.287-.361 0-.732-.1907-1.1133-.572a.098.098 0 00-.0716-.0306c-.034 0-.0612.0102-.0816.0307l-.48.48c-.0409.0613-.0376.1124.01.1532.1363.1157.2555.2129.3576.2911.1021.0783.1906.1413.2657.189.354.1975.7285.2961 1.1237.2961.6808 0 1.2068-.1925 1.5781-.577.371-.3848.5565-.9484.5565-1.6903V9.8196c0-.068-.034-.102-.102-.102h-.7049c-.0682 0-.1022.034-.1022.102v.2043c-.3474-.2657-.7763-.3985-1.287-.3985zm6.7457 0c-.6537 0-1.185.211-1.5936.6332-.4427.4632-.664 1.0283-.664 1.6956 0 .7083.225 1.2905.6743 1.7467.463.463 1.042.6945 1.7366.6945.6467 0 1.2154-.1838 1.7057-.5515.0545-.041.0545-.0884 0-.143l-.4802-.4903c-.041-.0409-.0919-.0409-.1533 0-.2998.2112-.6368.3167-1.0112.3167-.4222 0-.7729-.119-1.052-.3576-.2452-.2248-.3882-.5038-.429-.8375h3.3197c.0679 0 .1022-.0341.1022-.1023l.01-.2244c.0341-.6878-.1668-1.26-.6025-1.7162-.4224-.4426-.9432-.664-1.5627-.664zm-.0206.7865c.3268 0 .6062.1056.8377.3166.2452.211.371.4734.378.7865h-2.4618c.0613-.3269.2077-.5925.4392-.7968.2313-.2042.5004-.3063.8069-.3063zm-11.4249.102c.6196 0 1.0146.2181 1.1848.6538v1.6854c-.1702.4358-.5755.6538-1.2155.6538-.3133 0-.5687-.0986-.7661-.2963-.2656-.2518-.3983-.6538-.3983-1.2053 0-.9941.3984-1.4914 1.1951-1.4914zm4.802 0c.6196 0 1.0148.2181 1.1851.6538h-.0002v1.6854c-.1703.4358-.5755.6538-1.2155.6538-.3132 0-.5686-.0986-.7661-.2963-.2655-.2518-.3983-.6538-.3983-1.2053 0-.9941.3983-1.4914 1.195-1.4914zm-8.3586 1.6547v1.0215c-.286.286-.6675.412-1.1441.3779-.1703-.0135-.32-.0663-.4493-.1582-.1294-.0919-.2045-.2129-.2249-.3627-.0341-.2657.1158-.47.4495-.6129.2452-.1088.7013-.1974 1.3688-.2656z",
});

/** Sentry: the mark (Simple Icons, CC0). */
export const Sentry = brand({
  title: "Sentry",
  hex: "#362D59",
  viewBox: "0 0 24 24",
  path: "M13.91 2.505c-.873-1.448-2.972-1.448-3.844 0L6.904 7.92a15.478 15.478 0 0 1 8.53 12.811h-2.221A13.301 13.301 0 0 0 5.784 9.814l-2.926 5.06a7.65 7.65 0 0 1 4.435 5.848H2.194a.365.365 0 0 1-.298-.534l1.413-2.402a5.16 5.16 0 0 0-1.614-.913L.296 19.275a2.182 2.182 0 0 0 .812 2.999 2.24 2.24 0 0 0 1.086.288h6.983a9.322 9.322 0 0 0-3.845-8.318l1.11-1.922a11.47 11.47 0 0 1 4.95 10.24h5.915a17.242 17.242 0 0 0-7.885-15.28l2.244-3.845a.37.37 0 0 1 .504-.13c.255.14 9.75 16.708 9.928 16.9a.365.365 0 0 1-.327.543h-2.287c.029.612.029 1.223 0 1.831h2.297a2.206 2.206 0 0 0 1.922-3.31z",
});

/** Supabase: the bolt (Simple Icons, CC0). */
export const Supabase = brand({
  title: "Supabase",
  hex: "#3FCF8E",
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

/** Firecrawl: an orange flame with a warm core (no vector logo is published). */
export const Firecrawl = colorBrand({
  title: "Firecrawl",
  viewBox: "0 0 24 24",
  paths: [
    [
      "M12.5 1.5C13.4 5.2 18.5 8 18.5 14.5a6.5 6.5 0 0 1-13 0c0-2.8 1.4-4.9 2.8-6.3.2 1.5.8 2.6 1.9 3.2-.2-3.7.8-7 3.3-9.9z",
      "#FA5D19",
    ],
    [
      "M12 21a2.8 2.8 0 0 1-2.8-2.8c0-1.7 1.4-2.9 2.8-4.9 1.4 2 2.8 3.2 2.8 4.9A2.8 2.8 0 0 1 12 21z",
      "#FFC53D",
    ],
  ],
});
