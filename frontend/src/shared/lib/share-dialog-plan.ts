/**
 * What each share dialog shows in the hosted app and in the Mac app.
 *
 * In the Mac app (local mode) no share link to an item on this computer can
 * work for another person, so the link and people controls give way to the
 * notice. The optimization dialog keeps its Explore visibility control there:
 * it changes what the local Explore page lists and has no other place in the
 * UI. An item of the linked hosted account (the Web source) shares as in the
 * hosted app, through the hosted proxy.
 */

export type ShareDialogKind = "optimization" | "dataset" | "artifact" | "chat";

export interface ShareDialogPlan {
  /** Fetch the item's sharing state when the dialog opens. */
  loadSharing: boolean;
  /** Show the hosted-account notice. */
  showLocalNotice: boolean;
  /** Show invite, members, general access and the copy-link row. */
  showLinkAndPeople: boolean;
  /** Show the Explore Public/Private control (optimizations only). */
  showExploreVisibility: boolean;
}

/**
 * The sections of the `kind` share dialog, for hosted (`false`) or local
 * (`true`) mode. `hostedItem` marks an item of the linked hosted account.
 */
export function shareDialogPlan(
  kind: ShareDialogKind,
  localMode: boolean,
  hostedItem = false,
): ShareDialogPlan {
  const onThisMac = localMode && !hostedItem;
  const showExploreVisibility = kind === "optimization";
  return {
    loadSharing: !onThisMac || showExploreVisibility,
    showLocalNotice: onThisMac,
    showLinkAndPeople: !onThisMac,
    showExploreVisibility,
  };
}
