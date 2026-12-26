/**
 * What the runner meets on its way: made with a compass and a ruler, as the animals are, so
 * only circle arcs, straight lines and sharp corners.
 *
 * A drawing stands on y = 0 and goes up to -height. "solids" are closed outlines from back to
 * front, filled with the ground colour, "lines" are open strokes, "dots" are filled with ink. Boxes
 * are what the runner can hit, as [left, bottom above the base, width, height], a little
 * inside the drawing.
 */

export type Box = readonly [x: number, bottom: number, width: number, height: number];

export type ObstacleArt = { solids: readonly string[]; lines?: string; dots?: string };

export type ObstacleKind = {
  id: string;
  width: number;
  height: number;
  boxes: readonly Box[];
  /** One drawing, or two that alternate for a creature that swims or flies. */
  frames: readonly ObstacleArt[];
  /** The largest number that can stand side by side. */
  group: number;
  /** A creature in the water or in the air, which comes at one of three heights. */
  flies?: boolean;
};

const coral: ObstacleKind = {
  id: "coral",
  width: 24,
  height: 34,
  group: 3,
  boxes: [
    [9, 0, 6, 31],
    [4, 14, 14, 6],
  ],
  frames: [
    {
      solids: [
        "M11.4-1L18.1-13.7A3 1.3 34.6 0 1 23.1-10.3L14.6-1Z",
        "M10.6-9L17.1-28.3A3.2 1.4 24 0 1 22.9-25.7L13.4-9Z",
        "M10.4-3L.7-19A3.6 1.5 -24.6 0 1 7.3-22L13.6-3Z",
        "M9.2 0L7.4-31.9A4 1.6 -1.1 0 1 15.4-32.1L14.8 0Z",
      ],
      lines: "M18.1-13.7A3 1.3 34.6 0 0 23.1-10.3M17.1-28.3A3.2 1.4 24 0 0 22.9-25.7M.7-19A3.6 1.5 -24.6 0 0 7.3-22M7.4-31.9A4 1.6 -1.1 0 0 15.4-32.1",
    },
  ],
};

const kelp: ObstacleKind = {
  id: "kelp",
  width: 15,
  height: 46,
  group: 3,
  boxes: [
    [4, 0, 7, 43],
    [2, 13, 11, 18],
  ],
  frames: [
    {
      solids: [
        "M7.5-3A14.6 14.6 0 0 1 1-18A14.6 14.6 0 0 1 7.5-3Z",
        "M7.5-10A14.6 14.6 0 0 1 14-25A14.6 14.6 0 0 1 7.5-10Z",
        "M7.5-17A14.6 14.6 0 0 1 1-32A14.6 14.6 0 0 1 7.5-17Z",
        "M7.5-24A13.2 13.2 0 0 1 14-38A13.2 13.2 0 0 1 7.5-24Z",
        "M7.5-26A18.2 18.2 0 0 1 7.5-46A18.2 18.2 0 0 1 7.5-26Z",
      ],
      lines: "M7.5 0V-38",
    },
  ],
};

const reefRock: ObstacleKind = {
  id: "reef-rock",
  width: 34,
  height: 26,
  group: 2,
  boxes: [
    [3, 0, 28, 8],
    [10, 8, 16, 14],
  ],
  frames: [
    {
      solids: [
        "M7 0V-14A11 11 0 0 1 29-14V0Z",
        "M1 0V-4A7.5 7.5 0 0 1 16-4V0Z",
        "M20 0V-3A6.5 6.5 0 0 1 33-3V0Z",
      ],
      lines: "M12.5-13A5.5 5.5 0 0 1 23.5-13M6 0V-4A2.5 2.5 0 0 1 11-4V0",
    },
  ],
};

const driftwood: ObstacleKind = {
  id: "driftwood",
  width: 40,
  height: 23,
  group: 1,
  boxes: [
    [4, 0, 31, 12],
    [14, 12, 6, 8],
  ],
  frames: [
    {
      solids: [
        "M15-10L12.5-21.5L17.5-23L23-10Z",
        "M6 0A3.5 6.5 0 0 1 6-13H35L32-9.5L38.5-7.5L34-4.5L37 0Z",
      ],
      lines: "M6 0A3.5 6.5 0 0 0 6-13M15-4.5H26M20-8.5H28",
    },
  ],
};

const reeds: ObstacleKind = {
  id: "reeds",
  width: 22,
  height: 42,
  group: 2,
  boxes: [
    [3, 0, 16, 26],
    [8, 26, 5, 13],
  ],
  frames: [
    {
      solids: [
        "M8 0A21.2 21.2 0 0 1 .8-15A21.2 21.2 0 0 1 8 0Z",
        "M14 0A17.3 17.3 0 0 1 21.4-13A17.3 17.3 0 0 1 14 0Z",
        "M1.8-21V-30A2.3 2.3 0 0 1 6.4-30V-21Z",
        "M8.7-28V-38A2.3 2.3 0 0 1 13.3-38V-28Z",
        "M15.6-16V-25A2.3 2.3 0 0 1 20.2-25V-16Z",
      ],
      lines: "M8 0L4.1-21M11 0V-28M14 0L17.9-16M4.1-32.3V-35M17.9-27.3V-30",
    },
  ],
};

const horsetail: ObstacleKind = {
  id: "horsetail",
  width: 18,
  height: 44,
  group: 3,
  boxes: [
    [6, 0, 6, 41],
    [2, 11, 14, 21],
  ],
  frames: [
    {
      solids: [
        "M5.8 0L6.8-35H11.2L12.2 0Z",
        "M9-33A6.8 6.8 0 0 1 9-44A6.8 6.8 0 0 1 9-33Z",
      ],
      lines: "M6.1-9H11.9M6.4-19H11.6M6.7-29H11.3M6.1-9L.6-18M11.9-9L17.4-18M6.4-19L1.6-28M11.6-19L16.4-28M6.7-29L3-36M11.3-29L15-36",
    },
  ],
};

const stump: ObstacleKind = {
  id: "stump",
  width: 30,
  height: 25,
  group: 2,
  boxes: [
    [6, 0, 18, 22],
    [3, 0, 24, 3],
  ],
  frames: [
    {
      solids: [
        "M2.5 0A8 8 0 0 0 5.5-6V-21H24.5V-6A8 8 0 0 0 27.5 0Z",
        "M5.5-21A9.5 3.6 0 0 1 24.5-21A9.5 3.6 0 0 1 5.5-21Z",
      ],
      lines: "M11-21A4 1.3 0 0 1 19-21A4 1.3 0 0 1 11-21ZM12-12V-3M18-10V-5",
    },
  ],
};

const boulder: ObstacleKind = {
  id: "boulder",
  width: 32,
  height: 24,
  group: 2,
  boxes: [
    [3, 0, 26, 11],
    [10, 11, 16, 9],
  ],
  frames: [
    {
      solids: [
        "M1 0L4-11L12-21L22-23.5L29-14L31 0Z",
      ],
      lines: "M12-21L15-12L10-5M15-12L29-14",
    },
  ],
};

const cycad: ObstacleKind = {
  id: "cycad",
  width: 32,
  height: 42,
  group: 2,
  boxes: [
    [12, 0, 8, 38],
    [5, 24, 22, 10],
  ],
  frames: [
    {
      solids: [
        "M16-18A15.6 15.6 0 0 1 .6-25A15.6 15.6 0 0 1 16-18Z",
        "M16-18A15.6 15.6 0 0 1 31.4-25A15.6 15.6 0 0 1 16-18Z",
        "M16-18A23.7 23.7 0 0 1 5-37A23.7 23.7 0 0 1 16-18Z",
        "M16-18A23.7 23.7 0 0 1 27-37A23.7 23.7 0 0 1 16-18Z",
        "M16-18A27.1 27.1 0 0 1 16-42A27.1 27.1 0 0 1 16-18Z",
        "M11 0L12.5-19H19.5L21 0Z",
      ],
      lines: "M11.5-6L16-2.6L20.5-6M12-12.5L16-9.4L20-12.5",
    },
  ],
};

const fir: ObstacleKind = {
  id: "fir",
  width: 22,
  height: 44,
  group: 3,
  boxes: [
    [8, 0, 6, 39],
    [4, 7, 14, 13],
  ],
  frames: [
    {
      solids: [
        "M9 0V-8H13V0Z",
        "M1-6L11-25L21-6Z",
        "M3-17L11-35L19-17Z",
        "M5-28L11-43.5L17-28Z",
      ],
    },
  ],
};

const termiteMound: ObstacleKind = {
  id: "termite-mound",
  width: 27,
  height: 41,
  group: 2,
  boxes: [
    [3, 0, 20, 9],
    [10, 9, 8, 24],
  ],
  frames: [
    {
      solids: [
        "M5 0A64 64 0 0 1 14-41A64 64 0 0 1 23 0Z",
        "M1 0A28 28 0 0 1 7-19A28 28 0 0 1 13 0Z",
        "M16 0A16 16 0 0 1 21-12.5A16 16 0 0 1 26 0Z",
      ],
      lines: "M14-33V-27M14-19V-14",
      dots: "M16.2-21A1.3 1.3 0 1 1 18.8-21A1.3 1.3 0 1 1 16.2-21ZM5.7-8A1.3 1.3 0 1 1 8.3-8A1.3 1.3 0 1 1 5.7-8Z",
    },
  ],
};

const acacia: ObstacleKind = {
  id: "acacia",
  width: 32,
  height: 36,
  group: 2,
  boxes: [
    [13, 0, 6, 19],
    [5, 19, 22, 7],
    [10, 26, 12, 7],
  ],
  frames: [
    {
      solids: [
        "M13.6 0L14.8-21H17.2L18.4 0Z",
        "M5-26A11.2 11.2 0 0 1 27-26Z",
        "M.8-19A19 19 0 0 1 31.2-19Z",
      ],
      lines: "M15.6-8L8-19M16.6-10L24-19",
    },
  ],
};

const jellyfish: ObstacleKind = {
  id: "jellyfish",
  width: 26,
  height: 30,
  group: 1,
  flies: true,
  boxes: [
    [3, 14, 20, 12],
    [6, 3, 14, 11],
  ],
  frames: [
    {
      solids: [
        "M1.4-18A11.6 11.6 0 0 1 24.6-18V-14A3.87 3.87 0 0 1 16.9-14A3.87 3.87 0 0 1 9.1-14A3.87 3.87 0 0 1 1.4-14Z",
      ],
      lines: "M6-15A9 9 0 0 0 6-7.5A9 9 0 0 1 6 0M13-15A9 9 0 0 0 13-7.5A9 9 0 0 1 13 0M20-15A9 9 0 0 0 20-7.5A9 9 0 0 1 20 0M7-18A6 6 0 0 1 13-24",
    },
    {
      solids: [
        "M2.8-17A10.2 12 0 0 1 23.2-17V-14A3.4 3.4 0 0 1 16.4-14A3.4 3.4 0 0 1 9.6-14A3.4 3.4 0 0 1 2.8-14Z",
      ],
      lines: "M6-15A9 9 0 0 1 6-7.5A9 9 0 0 0 6 0M13-15A9 9 0 0 1 13-7.5A9 9 0 0 0 13 0M20-15A9 9 0 0 1 20-7.5A9 9 0 0 0 20 0M8-17A5 6 0 0 1 13-23",
    },
  ],
};

const nautiloid: ObstacleKind = {
  id: "nautiloid",
  width: 42,
  height: 18,
  group: 1,
  flies: true,
  boxes: [
    [8.5, 3, 13, 12],
    [22, 6, 11, 6],
  ],
  frames: [
    {
      solids: [
        "M15-1.8L41.5-9L15-16.2Z",
        "M15-1.8A7.2 7.2 0 0 1 15-16.2Z",
      ],
      lines: "M21-14.6A12 12 0 0 1 21-3.4M27-13A9 9 0 0 1 27-5M33-11.3A5 5 0 0 1 33-6.7M8.8-12.5A7 7 0 0 1 1-14M7.8-8.6H.5M8.6-5.4A7 7 0 0 0 1-3",
      dots: "M10.6-11.5A1.4 1.4 0 1 1 13.4-11.5A1.4 1.4 0 1 1 10.6-11.5Z",
    },
    {
      solids: [
        "M15-1.8L41.5-9L15-16.2Z",
        "M15-1.8A7.2 7.2 0 0 1 15-16.2Z",
      ],
      lines: "M21-14.6A12 12 0 0 1 21-3.4M27-13A9 9 0 0 1 27-5M33-11.3A5 5 0 0 1 33-6.7M8.8-12.5A7 7 0 0 0 1-11.5M7.8-8.6L.5-7M8.6-5.4A7 7 0 0 1 2.5-1",
      dots: "M10.6-11.5A1.4 1.4 0 1 1 13.4-11.5A1.4 1.4 0 1 1 10.6-11.5Z",
    },
  ],
};

const dragonfly: ObstacleKind = {
  id: "dragonfly",
  width: 42,
  height: 24,
  group: 1,
  flies: true,
  boxes: [
    [3, 7, 16, 7],
    [19, 8, 20, 4],
  ],
  frames: [
    {
      solids: [
        "M17-13L41-11V-8.4L17-7.4Z",
        "M17-12.5A12.9 12.9 0 0 1 32-19.5A12.9 12.9 0 0 1 17-12.5Z",
        "M14.5-12.5A10.5 10.5 0 0 1 23-25A10.5 10.5 0 0 1 14.5-12.5Z",
        "M10.6-10.4A4.4 4.4 0 1 1 19.4-10.4A4.4 4.4 0 1 1 10.6-10.4Z",
        "M2.2-10.4A4.4 4.4 0 1 1 11-10.4A4.4 4.4 0 1 1 2.2-10.4Z",
      ],
      lines: "M25-12.3V-7.7M30-11.9V-7.9M35-11.5V-8.1",
      dots: "M4-11.6A1.4 1.4 0 1 1 6.8-11.6A1.4 1.4 0 1 1 4-11.6Z",
    },
    {
      solids: [
        "M17-13L41-11V-8.4L17-7.4Z",
        "M18-9A12 12 0 0 1 32-1.5A12 12 0 0 1 18-9Z",
        "M15-9A7.4 7.4 0 0 1 22 1A7.4 7.4 0 0 1 15-9Z",
        "M10.6-10.4A4.4 4.4 0 1 1 19.4-10.4A4.4 4.4 0 1 1 10.6-10.4Z",
        "M2.2-10.4A4.4 4.4 0 1 1 11-10.4A4.4 4.4 0 1 1 2.2-10.4Z",
      ],
      lines: "M25-12.3V-7.7M30-11.9V-7.9M35-11.5V-8.1",
      dots: "M4-11.6A1.4 1.4 0 1 1 6.8-11.6A1.4 1.4 0 1 1 4-11.6Z",
    },
  ],
};

const pterosaur: ObstacleKind = {
  id: "pterosaur",
  width: 46,
  height: 30,
  group: 1,
  flies: true,
  boxes: [
    [6, 12, 12, 5],
    [18, 9, 18, 6],
  ],
  frames: [
    {
      solids: [
        "M16-11A25.6 25.6 0 0 1 45-12A25.6 25.6 0 0 1 16-11Z",
        "M.8-12.4L12-17.4L24-21L19-11Z",
        "M21-13L38-30A24 24 0 0 0 34-12.5Z",
      ],
      lines: "M3.5-12.4H13",
      dots: "M13.3-16A1.2 1.2 0 1 1 15.7-16A1.2 1.2 0 1 1 13.3-16Z",
    },
    {
      solids: [
        "M16-11A25.6 25.6 0 0 1 45-12A25.6 25.6 0 0 1 16-11Z",
        "M.8-12.4L12-17.4L24-21L19-11Z",
        "M21-10L38 0A24 24 0 0 1 34-11.5Z",
      ],
      lines: "M3.5-12.4H13",
      dots: "M13.3-16A1.2 1.2 0 1 1 15.7-16A1.2 1.2 0 1 1 13.3-16Z",
    },
  ],
};

const bird: ObstacleKind = {
  id: "bird",
  width: 38,
  height: 26,
  group: 1,
  flies: true,
  boxes: [
    [5, 8.5, 11, 7],
    [16, 6.5, 15, 7],
  ],
  frames: [
    {
      solids: [
        "M27-12L37.4-14.5V-6.5L27-7Z",
        "M8-11A18.7 18.7 0 0 1 33-9.4A18.7 18.7 0 0 1 8-11Z",
        "M8-15.6L.8-12.4L8-10.6Z",
        "M5.8-12.4A4.2 4.2 0 1 1 14.2-12.4A4.2 4.2 0 1 1 5.8-12.4Z",
        "M14.5-12L29-26A20 20 0 0 1 27-10.5Z",
      ],
      lines: "M20-12.2L25.5-17.5",
      dots: "M7.8-13.2A1.2 1.2 0 1 1 10.2-13.2A1.2 1.2 0 1 1 7.8-13.2Z",
    },
    {
      solids: [
        "M27-12L37.4-14.5V-6.5L27-7Z",
        "M8-11A18.7 18.7 0 0 1 33-9.4A18.7 18.7 0 0 1 8-11Z",
        "M8-15.6L.8-12.4L8-10.6Z",
        "M5.8-12.4A4.2 4.2 0 1 1 14.2-12.4A4.2 4.2 0 1 1 5.8-12.4Z",
        "M14.5-10L29 .4A20 20 0 0 0 27-11.5Z",
      ],
      lines: "M20-9.8L25-6",
      dots: "M7.8-13.2A1.2 1.2 0 1 1 10.2-13.2A1.2 1.2 0 1 1 7.8-13.2Z",
    },
  ],
};

export type Terrain = "sea" | "shallows" | "swamp" | "dry" | "forest" | "savanna";

/** The terrain of each stage, one for each animal in order, and what stands and flies there. */
export const STAGES: ReadonlyArray<{ terrain: Terrain; kinds: readonly ObstacleKind[] }> = [
  { terrain: "sea", kinds: [coral, kelp, reefRock, jellyfish] },
  { terrain: "sea", kinds: [coral, kelp, reefRock, nautiloid] },
  { terrain: "shallows", kinds: [reeds, driftwood, reefRock, nautiloid] },
  { terrain: "swamp", kinds: [horsetail, reeds, driftwood, dragonfly] },
  { terrain: "dry", kinds: [boulder, cycad, dragonfly] },
  { terrain: "dry", kinds: [boulder, cycad, stump, pterosaur] },
  { terrain: "forest", kinds: [stump, fir, cycad, pterosaur] },
  { terrain: "forest", kinds: [stump, fir, driftwood, bird] },
  { terrain: "savanna", kinds: [acacia, termiteMound, boulder, bird] },
  { terrain: "savanna", kinds: [acacia, termiteMound, boulder, bird] },
];
