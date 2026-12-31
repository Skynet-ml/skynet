import type { ComputerKind } from "@/features/local-engine/types";
import { Cloud, ComputerTower, Cube, Desktop, HardDrives, Laptop, LinuxLogo, type Icon } from "@/shared/ui/icons";

/** The picture of each kind of computer. */
export const KIND_ICONS: Record<ComputerKind, Icon> = {
  desktop: Desktop,
  laptop: Laptop,
  "mac-mini": Cube,
  "mac-studio": ComputerTower,
  server: HardDrives,
  cloud: Cloud,
  linux: LinuxLogo,
};
