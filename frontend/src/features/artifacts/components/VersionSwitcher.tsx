"use client";

import * as React from "react";

import { VersionRail } from "@/shared/ui/version-rail";

/** The chat card's attribute value for one version of one artifact. */
export function cardKey(artifactId: string, version: number): string {
  return `${artifactId}:${version}`;
}

/** The run's version rail for an artifact's versions, which are always 1 to `latest`. */
export function VersionSwitcher({
  artifactId,
  shown,
  latest,
  onPick,
}: {
  artifactId: string;
  /** The version on screen. */
  shown: number;
  latest: number;
  /** Pick a version; null is the latest. */
  onPick: (version: number | null) => void;
}) {
  const versions = React.useMemo(() => Array.from({ length: latest }, (_, i) => ({ number: i + 1 })), [latest]);
  return (
    <VersionRail
      versions={versions}
      index={shown - 1}
      triggerId={`artifact-version-trigger-${artifactId}`}
      onSelect={(i) => onPick(i + 1 === latest ? null : i + 1)}
    />
  );
}
