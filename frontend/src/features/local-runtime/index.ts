export {
  useLocalStatus,
  localAgentModel,
  localAgentEffort,
  hostCliCapabilities,
  hostCliChatModes,
  hostCliTurnModel,
  localModelRefusalMessage,
  useLocalAgentMenuModels,
} from "./hooks/use-local-models";
export { useLocalSkills } from "./hooks/use-local-skills";
export {
  MENU_GROUP_LABELS,
  isHostCliModelId,
  menuModelGroup,
  modelMentions,
  menuPickState,
  type MenuSide,
  ownKeyName,
  runEstimateLabelKey,
  usageCostNoteKey,
  RETIRED_AUTO_MODEL,
  subscriptionModels,
  subscriptionProposer,
  CLI_MODEL_DEFAULT,
  type CliModel,
  cliModelOptions,
  cliModelProposer,
} from "./lib/local-models";
export {
  SUBSCRIPTION_CLIS,
  SUBSCRIPTION_OFF,
  type SubscriptionCli,
  subscriptionFromPick,
  subscriptionPick,
} from "@/shared/lib/cli-providers";
export { cliLabel } from "@/shared/ui/cli-logo";
export { AddProviderDialog, ProviderSetupList, ProviderSignIn } from "./components/ProviderSetup";
export { PROVIDERS_CHANGED_EVENT } from "./lib/add-provider";
