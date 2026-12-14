export {
  useLocalStatus,
  localAgentModel,
  localAgentEffort,
  localModelRefusalMessage,
  useLocalAgentMenuModels,
} from "./hooks/use-local-models";
export { useLocalSkills } from "./hooks/use-local-skills";
export {
  MENU_GROUP_LABELS,
  menuModelGroup,
  menuPickState,
  type MenuSide,
  runEstimateLabelKey,
  usageChargedKey,
  usageCostNoteKey,
  RETIRED_AUTO_MODEL,
  subscriptionModels,
  subscriptionProposer,
} from "./lib/local-models";
export {
  hostCliPatch,
  hostCliValue,
  isCliProvider,
  SUBSCRIPTION_CLIS,
  type SubscriptionCli,
  subscriptionFromPick,
  subscriptionPick,
  withSupportedHostCli,
} from "@/shared/lib/cli-providers";
export { cliLabel, HostCliChoice, hostCliChoices } from "@/shared/ui/cli-logo";
export { HostAgentPermissionField } from "./components/HostAgentPermissionField";
