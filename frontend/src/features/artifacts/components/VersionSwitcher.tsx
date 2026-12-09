"use client";

import * as React from "react";

import { VersionRail } from "@/shared/ui/version-rail";

import type { ArtifactVersion } from "../lib/types";

/** The chat card's attribute value for one version of one artifact. */
export function cardKey(artifactId: string, version: number): string {
  return `${artifactId}:${version}`;
}

/** The run's version rail for an artifact's versions. */
export function VersionSwitcher({
  artifactId,
  versions,
  shown,
  latest,
  onPick,
}: {
  artifactId: string;
  versions: readonly ArtifactVersion[];
  /** The version on screen. */
  shown: number;
  latest: number;
  /** Pick a version; null is the latest. */
  onPick: (version: number | null) => void;
}) {
  const sorted = React.useMemo(() => [...versions].sort((a, b) => a.number - b.number), [versions]);
  const index = Math.max(
    0,
    sorted.findIndex((v) => v.number === shown),
  );
  return (
    <VersionRail
      versions={sorted}
      index={index}
      triggerId={`artifact-version-trigger-${artifactId}`}
      onSelect={(i) => {
        const picked = sorted[i]?.number ?? latest;
        onPick(picked === latest ? null : picked);
      }}
    />
  );
}
