"use client";

import * as React from "react";
import { Collapsible } from "radix-ui";
import {
  MENU_GROUP_LABELS,
  hostCliProvider,
  isHostCliModelId,
  menuModelGroup,
  menuPickState,
  ownKeyLogo,
  ownKeyName,
  RETIRED_AUTO_MODEL,
  type CliListState,
  type CliModelNote,
  type MenuSide,
} from "@/features/local-runtime";
import {
  ArrowClockwise,
  Check,
  CaretUp,
  Coins,
  Gift,
  Key,
  SealCheck,
  SignIn,
  Star,
  SquaresFour,
  TerminalWindow,
  UserCircle,
  X,
} from "@/shared/ui/icons";
import { ModelOptions } from "@/shared/ui/agent/model-options";
import { EffortSlider, SpeedBolts, effortHint } from "@/shared/ui/agent/effort-slider";

import { toast } from "react-toastify";
import { CommandKey } from "@/shared/hooks/use-command-key";
import { useWait } from "@/shared/hooks/use-wait";
import { startOpenRouterOAuth } from "@/shared/lib/api";
import { userErrorMessage } from "@/shared/lib/user-error";
import { IconBone } from "@/shared/ui/skeleton";
import { Spinner } from "@/shared/ui/spinner";
import { ColorDot } from "@/shared/ui/status-badge";
import { waitText } from "@/shared/ui/wait-progress";
import {
  cachedCatalog,
  getModelCatalog,
  getModelFastMode,
  isSavedKeyPick,
  type ModelFastMode,
} from "@/shared/lib/model-catalog";
import { liveEffort } from "@/shared/lib/effort-slider";
import { effortLabel, effortsFor, supportsEffortSlider } from "@/shared/lib/model-efforts";
import { msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { pickedTierLabel, useOptionPicks } from "@/shared/lib/model-options";
import { cn } from "@/shared/lib/utils";
import { useDevicePrefs } from "@/shared/lib/device-prefs";
import { EffortBars } from "@/shared/ui/agent/effort-bars";
import { Segmented } from "@/shared/ui/segmented";
import { ProviderLogo } from "@/shared/ui/provider-logo";
import { CliModelName } from "@/shared/ui/cli-model-name";
import { cliModelName, runCliLabel } from "@/shared/lib/cli-providers";
import { arrangeCliModels, cliModelId, contextChoice, menuRowValue } from "@/shared/lib/cli-model-list";
import { saveCliModelPrefs, useCliModelPrefs } from "@/shared/lib/cli-model-prefs";
import { ModelDetailsTip } from "@/shared/ui/model-details-tip";
import {
  catalogFallbackModel,
  modelDisplayName,
  modelLabName,
  modelLogoSlug,
  modelProviderSlug,
  type DefaultModelFlag,
} from "@/shared/lib/model-provider";
import type { CatalogModel, ModelCatalogResponse } from "@/shared/types/api";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { SearchInput } from "@/shared/ui/search-input";

interface ComposerModelMenuProps {
  /** LiteLLM id of the chosen model; ``null`` runs the catalog's default. */
  value: string | null;
  onChange: (model: string | null) => void;
  /** Reasoning-effort level for the chosen model; ``null`` runs its default. */
  effort: string | null;
  onEffortChange: (effort: string | null) => void;
  /** Fast mode for the next turn, when the selected OpenRouter model supports it. */
  fast?: boolean;
  onFastChange?: (on: boolean) => void;
  /** Ultrafast tier for the next turn, when the selected OpenRouter model has it. */
  ultrafast?: boolean;
  onUltrafastChange?: (on: boolean) => void;
  disabled?: boolean;
  /**
   * Catalog flag naming the model that runs with no pick. Interviews run the
   * fast `is_interview_default`; it falls back to `is_default` when absent.
   */
  defaultFlag?: DefaultModelFlag;
  /**
   * Lists exactly these models instead of the catalog, e.g. the local build's
   * own-key models. The first one runs with no pick.
   */
  models?: CatalogModel[];
  /** Full side-scoped catalog for search and resolving saved selections. */
  allModels?: CatalogModel[];
  /**
   * The models of the account's saved keys, which a hosted chat lists next to
   * the catalog. Each row's id names its key. Empty or absent with no key.
   */
  keyModels?: readonly CatalogModel[];
  /**
   * The Mac app side the given list belongs to. A saved pick from the other
   * side is hidden, not cleared, so it comes back when the user switches.
   */
  side?: MenuSide;
  /** Lets /model and /thinking open the menu: on the model list, or on the effort slider. */
  openRef?: React.Ref<ModelMenuHandle>;
  /** The accounts of the running model's CLI; absent when there is nothing to choose. */
  accounts?: ModelMenuAccounts;
  /** The state of the CLI models of the chat's accounts; absent where no CLI runs. */
  cliModels?: ModelMenuCliModels;
}

/** Whether the list has the CLI models of the chat's accounts yet. */
export interface ModelMenuCliModels {
  state: CliListState;
  onRetry: () => void;
  /** The name of a CLI pick that the list does not have. */
  pickName?: string;
  /** What the list of a CLI lacks: a service, or models that need a newer CLI. */
  notes?: readonly CliModelNote[];
  /** Stops the Antigravity sign-in that a pick started; present only while it runs. */
  onCancelAntigravity?: () => void;
  /** Lists Antigravity's models again; present only after that failed. */
  onRetryAntigravity?: () => void;
}

/** The accounts a chat can use for the CLI that runs its model. */
export interface ModelMenuAccounts {
  /** `continues` marks another account that goes on with the chat's CLI session. */
  rows: Array<{
    id: string;
    name: string;
    paused: boolean;
    disabled: boolean;
    continues?: boolean;
    /** The user's own color for the account. */
    color?: string | null;
  }>;
  /** The account of the next message; null when the user removed it. */
  current: string | null;
  /** What a switch does, or why the user must choose. */
  note: string | null;
  onPick: (id: string) => void;
  /** Loads the accounts again; present only when they did not load. */
  onRetry?: () => void;
  /** Opens the place that adds and changes accounts. */
  onManage: () => void;
}

/** Opens the model menu from outside, as the slash commands do. */
export interface ModelMenuHandle {
  open: (view: "models" | "effort") => void;
  /** Open the models, or close the menu. */
  toggle: () => void;
}

/** Where a row runs: a signed-in CLI, the user's own key, or Skynet credits. */
type ModelSource = "cli" | "byok" | "managed";
/**
 * The menu's sections (SKY-1361). The Local side lists one per source; the
 * Web side lists Suggested, All and the account's own keys.
 */
type ModelSection = "favorites" | "suggested" | "all" | "free" | ModelSource;

function modelSource(model: CatalogModel): ModelSource {
  if (isHostCliModelId(model.value)) return "cli";
  return menuModelGroup(model) === "byok" ? "byok" : "managed";
}

// Caps the fallback list when the catalog flags no featured models (a
// listing that carries no release dates or benchmarks).
/** A view toggle's tooltip: the view's name over one line that says what it lists. */
function ViewTip({ name, text }: { name: string; text: string }) {
  return (
    <>
      <span className="block font-medium">{name}</span>
      <span className="block opacity-75">{text}</span>
    </>
  );
}

const FALLBACK_LIST_CAP = 50;

/**
 * Whether the menu sets aside a saved effort while it hides the saved pick (a
 * pick from the other side): the menu names no model yet, or one that does
 * not take that effort. The effort stays saved for the pick, but the chip and
 * the request (replacedPickEffort) leave it out.
 */
export function hiddenPickEffortStale(
  hidden: boolean,
  effort: string | null,
  current: CatalogModel | undefined,
  efforts: readonly string[],
): boolean {
  if (!hidden || !effort) return false;
  return !current?.supports_thinking || !efforts.includes(effort);
}

/**
 * The model that runs with no pick, as the chip names it: a given list's first
 * listed row, else the first of `available` (the full side list or catalog);
 * with no list, the catalog's flagged default. The slash commands use it too,
 * so /model checks the model the chip names.
 */
export function menuDefaultModel(
  models: readonly CatalogModel[] | undefined,
  available: readonly CatalogModel[],
  defaultFlag: DefaultModelFlag = "is_default",
): CatalogModel | null {
  if (!models) return catalogFallbackModel(available, defaultFlag);
  return models.find((m) => m.available !== false) ?? available[0] ?? null;
}

interface CliNotice {
  text: string;
  busy: boolean;
  action?: { label: string; icon: React.ReactNode; run: () => void };
}

/** When `active` became true (`Date.now()`), so a menu that opens later shows the whole time. */
function useSince(active: boolean): number | null {
  const [since, setSince] = React.useState<number | null>(null);
  React.useEffect(() => setSince(active ? Date.now() : null), [active]);
  return since;
}

/**
 * The state of a CLI list above the models. It stays mounted without a notice, so the end of
 * a load teaches the next one. It holds the clock itself, so a tick does not draw the catalog.
 */
function CliNoticeRow({
  waitKey,
  subject,
  since,
  notice,
  failed,
}: {
  waitKey: string;
  subject?: string;
  since: number | null;
  notice: CliNotice | null;
  failed: boolean;
}) {
  const wait = useWait({
    key: waitKey,
    active: !!notice?.busy,
    subject,
    startedAt: since,
    failed,
  });
  if (!notice) return null;
  const shown = wait && waitText(wait);
  return (
    <div className="flex shrink-0 items-center gap-2 px-3 pb-2 text-xs text-muted-foreground">
      {notice.busy &&
        (wait ? <Spinner now className="size-3.5 shrink-0" /> : <IconBone className="size-3.5" />)}
      <p role="status" className="min-w-0 flex-1">
        {notice.text}
      </p>
      {shown && (
        <span
          role="progressbar"
          aria-label={notice.text}
          aria-valuetext={[shown.percent, shown.time].filter(Boolean).join(", ")}
          className="shrink-0 tabular-nums"
        >
          {shown.percent} {shown.time}
        </span>
      )}
      {notice.action && (
        <DropdownMenuItem
          className="shrink-0 gap-1.5 text-xs text-foreground"
          onSelect={(event) => {
            // The menu stays open to show the models.
            event.preventDefault();
            notice.action!.run();
          }}
        >
          {notice.action.icon}
          {notice.action.label}
        </DropdownMenuItem>
      )}
    </div>
  );
}

/**
 * Open the effort slider first; the model name unfolds the list above it. The
 * whole catalog goes through it, so it draws again only when its props change.
 */
export const ComposerModelMenu = React.memo(function ComposerModelMenu({
  value: rawValue,
  onChange,
  effort: savedEffort,
  onEffortChange,
  fast = false,
  onFastChange,
  ultrafast = false,
  onUltrafastChange,
  disabled,
  defaultFlag = "is_default",
  models,
  allModels,
  keyModels,
  side,
  openRef,
  accounts,
  cliModels,
}: ComposerModelMenuProps) {
  const savedValue = rawValue === RETIRED_AUTO_MODEL ? null : rawValue;
  React.useEffect(() => {
    if (savedEffort === "none") onEffortChange(null);
  }, [savedEffort, onEffortChange]);
  const cliSince = useSince(cliModels?.state === "loading");
  const antigravityRuns = !!cliModels?.onCancelAntigravity;
  const antigravitySince = useSince(antigravityRuns);
  const [antigravityStopped, setAntigravityStopped] = React.useState(false);
  // The row's effects run before this one, so the end of a stopped list still finds the mark.
  React.useEffect(() => {
    if (!antigravityRuns) setAntigravityStopped(false);
  }, [antigravityRuns]);
  const [open, setOpen] = React.useState(false);
  const [search, setSearch] = React.useState("");
  // Null follows the current pick, so the menu opens on the pick's section.
  const [section, setSection] = React.useState<ModelSection | null>(null);
  // The side the list last slid in from: "all" from the end, "suggested" from the start.
  const [slide, setSlide] = React.useState<"suggested" | "all" | null>(null);
  const searchRef = React.useRef<HTMLInputElement>(null);
  // Starts empty on server and client alike: the cache lives in localStorage,
  // so seeding the first render from it would not match the SSR markup.
  const [catalog, setCatalog] = React.useState<ModelCatalogResponse | null>(null);
  // The synchronous cache may be stale (served without a TTL so the menu is
  // never empty) — always adopt the revalidated catalog when it lands.
  React.useEffect(() => {
    let cancelled = false;
    const cached = cachedCatalog();
    if (cached) setCatalog(cached);
    getModelCatalog()
      .then((c) => {
        if (!cancelled) setCatalog(c);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);

  const catalogRows = React.useMemo(
    () => (allModels ?? models)?.filter((m) => m.available !== false) ??
      (catalog?.models ?? []).filter((m) => m.available),
    [allModels, models, catalog],
  );
  const available = React.useMemo(
    () => (keyModels?.length ? [...catalogRows, ...keyModels] : catalogRows),
    [catalogRows, keyModels],
  );
  const sourceModels = allModels ?? models ?? catalog?.models;
  // A saved pick the live catalog no longer lists (a withdrawn model) would
  // name a dead id on the chip. Only judged against a loaded, non-empty
  // catalog so a gateway outage never wipes a valid pick. A pick from the
  // other side is no pick here, but it stays saved for that side.
  // A hosted pick of a saved key stays also when no key lists it now: without it
  // the next message would run on credit. The server then names the missing key.
  const { unlisted, stale } =
    !side && isSavedKeyPick(savedValue)
      ? { unlisted: false, stale: false }
      : menuPickState(savedValue, sourceModels, side);
  const value = savedValue && !unlisted ? savedValue : null;
  React.useEffect(() => {
    if (stale) {
      onChange(null);
      onEffortChange(null);
    }
  }, [stale, onChange, onEffortChange]);

  // The backend flags each leading lab's newest models from provider
  // metadata. A gateway that flags none falls back to the plain list rather
  // than an empty menu.
  const featured = React.useMemo(() => {
    if (models) return models.filter((m) => m.available !== false);
    const rows = catalogRows.filter((m) => m.featured);
    return rows.length ? rows : catalogRows.slice(0, FALLBACK_LIST_CAP);
  }, [models, catalogRows]);
  // A previously chosen model outside the shortlist keeps its checkmarked
  // row next time the menu opens.
  const currentExtra =
    value && !featured.some((m) => m.value === value)
      ? (available.find((m) => m.value === value) ?? null)
      : null;

  // No pick runs the catalog's flagged default, so the chip names it and its
  // efforts apply.
  // Until the CLI models are known, the first row is not what a turn with no pick runs.
  const cliKnown = !cliModels || cliModels.state === "ready";
  const catalogDefault = cliKnown ? menuDefaultModel(models, catalogRows, defaultFlag) : null;
  const effective = value ?? catalogDefault?.value ?? null;
  const current = available.find((m) => m.value === effective);
  const { listed, effectiveRow, context, isFavorite, favoritesOf } = useArrangedRows(available, effective);
  const displayName = effective
    ? ((!current && cliModels?.pickName) || modelDisplayName(effective, available))
    : msg("agent.model_menu.effort_default");
  const effectiveCli = effective && isHostCliModelId(effective) ? hostCliProvider(effective) : null;
  const ownKey = !!current && modelSource(current) === "byok";
  // A model with no effort control gets no slider track, only its name line.
  const efforts =
    current && !supportsEffortSlider(current)
      ? []
      : effortsFor(effective, available).filter((level) => level !== "none");
  const effort = liveEffort(savedEffort, efforts);
  const effortStale = hiddenPickEffortStale(
    !!savedValue && unlisted && !stale,
    effort,
    current,
    efforts,
  );
  const shownEffort = effortStale ? null : effort;
  const { effortDisplay } = useDevicePrefs();
  const [fastCheck, setFastCheck] = React.useState<
    ({ model: string } & ModelFastMode) | null
  >(null);
  const hasFastControl = !!onFastChange || !!onUltrafastChange;
  React.useEffect(() => {
    if (!hasFastControl || !effective?.startsWith("openrouter/")) return;
    let cancelled = false;
    getModelFastMode(effective)
      .then((tiers) => {
        if (!cancelled) setFastCheck({ model: effective, ...tiers });
      })
      .catch(() => {
        if (!cancelled)
          setFastCheck({ model: effective, fast: false, ultrafast: false, fastPrice: null, ultrafastPrice: null });
      });
    return () => {
      cancelled = true;
    };
  }, [effective, hasFastControl]);
  // A local CLI row says itself whether its CLI takes fast mode.
  const fastShown =
    !!onFastChange &&
    ((isHostCliModelId(effective) && current?.supports_fast === true) ||
      (fastCheck?.model === effective && fastCheck.fast));
  // OpenRouter rows carry no fast flag; the async check decides once it answers for this model.
  const fastRefused = fastCheck?.model === effective && !fastCheck.fast;
  React.useEffect(() => {
    if (fast && fastRefused) onFastChange?.(false);
  }, [fast, fastRefused, onFastChange]);
  const ultrafastShown =
    !!onUltrafastChange && fastCheck?.model === effective && fastCheck.ultrafast;
  const ultrafastRefused = fastCheck?.model === effective && !fastCheck.ultrafast;
  React.useEffect(() => {
    if (ultrafast && ultrafastRefused) onUltrafastChange?.(false);
  }, [ultrafast, ultrafastRefused, onUltrafastChange]);
  const optionPicks = useOptionPicks();
  const tier = pickedTierLabel(current?.options, effective ? optionPicks[effective] : undefined);
  const sliderRef = React.useRef<HTMLDivElement>(null);
  const focusPanel = () => sliderRef.current?.focus({ preventScroll: true });
  const [modelsOpen, setModelsOpen] = React.useState(false);
  const listRef = React.useRef<HTMLDivElement>(null);
  React.useEffect(() => {
    if (!modelsOpen) return;
    searchRef.current?.focus({ preventScroll: true });
  }, [modelsOpen]);

  // With no models, the list still opens on the Local side, and when it can offer Retry or Cancel.
  const noModels = available.length === 0;
  const opensEmpty =
    side === "local" ||
    cliModels?.state === "failed" ||
    !!cliModels?.onCancelAntigravity ||
    !!cliModels?.onRetryAntigravity;
  const blocked = disabled || (noModels && !opensEmpty);

  React.useImperativeHandle(
    openRef,
    () => {
      const show = (view: "models" | "effort") => {
        if (blocked) return;
        setSearch("");
        setSection(null);
        setSlide(null);
        setModelsOpen(view === "models" || noModels);
        setOpen(true);
      };
      return { open: show, toggle: () => (open ? setOpen(false) : show("models")) };
    },
    [blocked, noModels, open],
  );

  const pick = (model: string | null) => {
    onChange(model);
    // Effort only means something on a reasoning-capable model, and each
    // provider speaks its own vocabulary — carrying a level the new model
    // doesn't support would send a dead or rejected parameter.
    const target = model ?? catalogDefault?.value ?? null;
    const targetRow = available.find((m) => m.value === target);
    const levels = effortsFor(target, available);
    // "ultra" and "persistent" go on as Max to a model that does not list them.
    const next = liveEffort(savedEffort, levels);
    if (!target || !targetRow || !supportsEffortSlider(targetRow) || (next !== null && !levels.includes(next))) {
      onEffortChange(null);
    } else if (next !== savedEffort) {
      onEffortChange(next);
    }
    const keepsFast =
      isHostCliModelId(target) && targetRow?.supports_fast === true;
    if (fast && !target?.startsWith("openrouter/") && !keepsFast)
      onFastChange?.(false);
    if (ultrafast && !target?.startsWith("openrouter/")) onUltrafastChange?.(false);
  };

  const rowName = (row: CatalogModel) => {
    const name = modelDisplayName(row.value, available);
    return modelSource(row) === "cli" ? cliModelName(row.value, name) : name;
  };

  const choose = (model: string | null) => {
    pick(model);
    setModelsOpen(false);
    requestAnimationFrame(focusPanel);
  };
  // The picked row keeps its 1M context when the user picks it again.
  const chooseRow = (row: CatalogModel) =>
    choose(effective && row.value === effectiveRow ? effective : row.value);

  const searchableModels = React.useMemo(
    () => listed.map((model) => ({
      model,
      text: `${modelDisplayName(model.value, available)} ${model.value} ${model.provider} ${model.service ?? ""} ${modelSource(model) === "cli" ? runCliLabel(hostCliProvider(model.value) ?? "") : ""}`.toLocaleLowerCase(),
    })),
    [listed, available],
  );
  const query = search.trim().toLocaleLowerCase();
  const ownFree = available.filter((m) => modelSource(m) === "byok" && m.value.endsWith(":free"));
  const [connecting, setConnecting] = React.useState(false);
  const connectOpenRouter = async () => {
    setConnecting(true);
    try {
      const { authorize_url } = await startOpenRouterOAuth();
      window.location.assign(authorize_url);
    } catch (err) {
      toast.error(userErrorMessage(err, msg("agent.model_menu.free_connect_failed")));
      setConnecting(false);
    }
  };
  const terms = query.split(/\s+/);
  // Each row shows in one section, so Managed and a key can list one model
  // under two ids. An empty section does not show.
  const sectionRows: Partial<Record<ModelSection, CatalogModel[]>> = {};
  if (side === "local") {
    sectionRows.favorites = listed.filter(isFavorite);
    for (const key of ["cli", "byok", "managed"] as const) {
      sectionRows[key] = listed.filter((m) => modelSource(m) === key);
    }
  } else {
    const hosted = available.filter((m) => modelSource(m) !== "byok");
    const suggested = featured.filter((m) => modelSource(m) !== "byok");
    // A suggested list that holds every model shows once, as All.
    if (suggested.length && suggested.length < hosted.length) sectionRows.suggested = suggested;
    sectionRows.all = hosted;
    // OpenRouter limits free use per account, so free models run only on the user's own key.
    if (!models) sectionRows.free = ownFree.length ? ownFree : (catalog?.free ?? []);
    sectionRows.byok = available.filter((m) => modelSource(m) === "byok");
  }
  const sectionKeys = (Object.keys(sectionRows) as ModelSection[]).filter(
    (key) => sectionRows[key]!.length > 0,
  );
  const pickSection: ModelSection | undefined =
    current && (side === "local" || modelSource(current) === "byok")
      ? modelSource(current)
      : undefined;
  const activeSection =
    [section, pickSection].find((key) => key && sectionKeys.includes(key)) ?? sectionKeys[0];
  const toggleFavorite = async (row: CatalogModel, cli: string, favorites: readonly string[]) => {
    const model = cliModelId(row.value);
    // The first favorite adds a section, and the last one removes it. Neither may move the list.
    if (activeSection) setSection(activeSection);
    const saved = saveCliModelPrefs(cli, {
      favoriteModels: favorites.includes(model) ? favorites.filter((each) => each !== model) : [...favorites, model],
    });
    // A row that leaves the favorites takes the focus with it, and the menu would lose its keys.
    requestAnimationFrame(() => {
      if (document.activeElement === document.body) searchRef.current?.focus({ preventScroll: true });
    });
    try {
      await saved;
    } catch (err) {
      toast.error(userErrorMessage(err, msg("local_providers.wizard.save_failed")));
    }
  };
  const starOf = (row: CatalogModel): RowStar | undefined => {
    const cli = cliOfRow(row);
    const favorites = cli && favoritesOf(cli);
    if (!cli || !favorites) return undefined;
    const on = isFavorite(row);
    return {
      on,
      label: msg(on ? "cli_models.settings.unfavorite" : "cli_models.settings.favorite", { name: rowName(row) }),
      toggle: () => void toggleFavorite(row, cli, favorites),
    };
  };
  // Search always covers every model.
  const visibleModels = query
    ? searchableModels.filter(({ text }) => terms.every((term) => text.includes(term))).map(({ model }) => model)
    : (activeSection && sectionRows[activeSection]) || [];
  const shownClis = new Set(cliModels?.notes ? visibleModels.map(cliOfRow) : []);
  const notes = [
    ...NO_APP_TOOLS.filter((cli) => shownClis.has(cli)).map((cli) =>
      msg("agent.model_menu.no_app_tools", { cli: runCliLabel(cli) }),
    ),
    ...(cliModels?.notes ?? []).flatMap((note) => cliNoteLines(note, query)),
  ];
  // Own-key rows group under one header per key, the other rows per lab.
  const sections = modelSections(visibleModels);
  // Without an OpenRouter key the Free tab only names the models; a pick connects OpenRouter first.
  const freeConnect = !query && activeSection === "free" && !ownFree.length;
  // A pick outside the shortlist keeps its checkmarked row atop Suggested.
  const visibleExtra = !query && activeSection === "suggested" ? currentExtra : null;
  const resultsRef = React.useRef<HTMLDivElement>(null);
  React.useLayoutEffect(() => {
    if (resultsRef.current) resultsRef.current.scrollTop = 0;
  }, [query, activeSection]);
  const clearSearch = () => {
    setSlide(null);
    setSearch("");
    searchRef.current?.focus({ preventScroll: true });
  };
  const pickSectionKey = (next: ModelSection) => {
    if (activeSection && next !== activeSection) {
      setSlide(sectionKeys.indexOf(next) > sectionKeys.indexOf(activeSection) ? "all" : "suggested");
    }
    setSection(next);
  };
  // Two payers in one list, so each row names its own.
  const twoPayers = !side && !!keyModels?.length;
  const payerOf = (m: CatalogModel): string | undefined => {
    if (!twoPayers || freeConnect) return undefined;
    return modelSource(m) === "byok"
      ? msg("agent.model_menu.pays_key", { provider: ownKeyName(m) })
      : msg("agent.model_menu.pays_credit");
  };
  const sectionOptions: Record<ModelSection, { label: string; icon: React.ReactNode; tip: string }> = {
    favorites: {
      label: msg("agent.model_menu.tab_favorites"),
      icon: <Star aria-hidden className="size-5 shrink-0" />,
      tip: msg("agent.model_menu.tab_favorites_tip"),
    },
    suggested: {
      label: msg("agent.model_menu.tab_suggested"),
      icon: <SealCheck aria-hidden className="size-5 shrink-0" />,
      tip: msg("agent.model_menu.tab_suggested_tip"),
    },
    all: twoPayers
      ? {
          label: msg(MENU_GROUP_LABELS.credits),
          icon: <Coins aria-hidden className="size-5 shrink-0" />,
          tip: msg("agent.model_menu.source_managed_tip"),
        }
      : {
          label: msg("agent.model_menu.tab_all"),
          icon: <SquaresFour aria-hidden className="size-5 shrink-0" />,
          tip: msg("agent.model_menu.tab_all_tip"),
        },
    cli: {
      label: msg("agent.model_menu.source_cli"),
      icon: <TerminalWindow aria-hidden className="size-5 shrink-0" />,
      tip: msg("agent.model_menu.source_cli_tip"),
    },
    byok: {
      label: msg(twoPayers ? "agent.model_menu.tab_own_keys" : MENU_GROUP_LABELS.byok),
      icon: <Key aria-hidden className="size-5 shrink-0" />,
      tip: msg("agent.model_menu.source_byok_tip"),
    },
    free: {
      label: msg("agent.model_menu.tab_free"),
      icon: <Gift aria-hidden className="size-5 shrink-0" />,
      tip: msg("agent.model_menu.tab_free_tip"),
    },
    managed: {
      label: msg("agent.model_menu.source_managed"),
      icon: <Coins aria-hidden className="size-5 shrink-0" />,
      tip: msg("agent.model_menu.source_managed_tip"),
    },
  };
  const retryIcon = <ArrowClockwise aria-hidden className="size-3.5 shrink-0" />;
  // Antigravity lists its models apart from the other CLIs, so its notice shows next to theirs.
  let cliNotice: CliNotice | null = null;
  if (cliModels?.state === "failed") {
    cliNotice = {
      text: msg("cli_models.load_failed"),
      busy: false,
      action: { label: msg("local_providers.retry"), icon: retryIcon, run: cliModels.onRetry },
    };
  } else if (cliModels?.state === "loading") {
    cliNotice = { text: msg("cli_models.loading"), busy: true };
  }
  let antigravityNotice: CliNotice | null = null;
  if (cliModels?.onCancelAntigravity) {
    const cancel = cliModels.onCancelAntigravity;
    antigravityNotice = {
      text: msg("cli_models.antigravity"),
      busy: true,
      action: {
        label: msg("shared.agent.cancel"),
        icon: <X aria-hidden className="size-3.5 shrink-0" />,
        run: () => {
          setAntigravityStopped(true);
          cancel();
        },
      },
    };
  } else if (cliModels?.onRetryAntigravity) {
    antigravityNotice = {
      text: msg("cli_models.antigravity_failed"),
      busy: false,
      action: { label: msg("local_providers.retry"), icon: retryIcon, run: cliModels.onRetryAntigravity },
    };
  }
  const stepSection = (by: 1 | -1) => {
    const next = activeSection && !query ? sectionKeys[sectionKeys.indexOf(activeSection) + by] : undefined;
    if (!next) return false;
    pickSectionKey(next);
  };
  const jumpToRow = (index: number) => {
    const row = [...(visibleExtra ? [visibleExtra] : []), ...sections.flatMap(({ rows }) => rows)][index];
    if (!row) return false;
    if (freeConnect) void connectOpenRouter();
    else if (row === visibleExtra) choose(row.value);
    else chooseRow(row);
  };
  const modelRows = (
    <div
      ref={listRef}
      className="model-search-list flex min-h-0 flex-col overflow-hidden"
      onPointerMoveCapture={(e) => {
        // Hovering a result must not steal focus while the user types. A row's info tips still get
        // the move, since their tooltips open on it; the tip wrapper stops it before the row.
        if (document.activeElement === searchRef.current && !isRowTip(e.target)) e.stopPropagation();
      }}
      onPointerOutCapture={(e) => {
        if (document.activeElement === searchRef.current && !isRowTip(e.target)) e.stopPropagation();
      }}
      onKeyDownCapture={(e) => {
        const first = listRef.current?.querySelector('[role="menuitem"]');
        if (e.key === "ArrowUp" && e.target === first) {
          e.preventDefault();
          e.stopPropagation();
          searchRef.current?.focus();
        }
      }}
    >
      <CommandKey command="modelPicker.previousProvider" run={() => stepSection(-1)} />
      <CommandKey command="modelPicker.nextProvider" run={() => stepSection(1)} />
      {([1, 2, 3, 4, 5, 6, 7, 8, 9] as const).map((n) => (
        <CommandKey key={n} command={`modelPicker.jump.${n}`} run={() => jumpToRow(n - 1)} />
      ))}
      <div
        className="shrink-0 bg-card p-2"
        // Radix menus trap Tab; the search bar's buttons pass it on.
        onKeyDown={(e) => { if (e.key === "Tab") e.stopPropagation(); }}
      >
        <SearchInput
          size="lg"
          onClear={clearSearch}
          ref={searchRef}
          type="text"
          value={search}
          aria-label={msg("agent.model_menu.search")}
          placeholder={msg("agent.model_menu.search_placeholder")}
          onChange={(e) => {
            setSlide(null);
            setSearch(e.target.value);
          }}
          onKeyDown={(e) => {
            if (e.key === "Escape") return;
            // Keep typing and caret movement out of Radix's menu typeahead.
            e.stopPropagation();
            if (e.nativeEvent.isComposing) return;
            if (e.key === "Enter") {
              e.preventDefault();
              const first = visibleExtra ?? visibleModels[0];
              if (first) chooseRow(first);
            }
            if (e.key === "ArrowDown" || e.key === "ArrowUp") {
              e.preventDefault();
              const rows = listRef.current?.querySelectorAll<HTMLElement>('[role="menuitem"]');
              const row = e.key === "ArrowDown" ? rows?.[0] : rows?.[rows.length - 1];
              row?.focus();
            }
          }}
        />
        {sectionKeys.length > 1 && !query && (
          // Radix menus trap Tab; the switch passes it on like the search field does.
          <div className="model-view-toggle mt-2" onKeyDown={(e) => { if (e.key === "Tab") e.stopPropagation(); }}>
            <Segmented
              size="sm"
              iconOnly
              className="grid w-full"
              segmentClassName="lg:min-h-9"
              value={activeSection ?? null}
              onChange={pickSectionKey}
              label={msg("agent.model_menu.sources")}
              options={sectionKeys.map((key) => {
                const { label, icon, tip } = sectionOptions[key];
                const count = sectionRows[key]!.length;
                return {
                  value: key,
                  label: key === "all" ? `${label} (${count})` : label,
                  icon,
                  tip: <ViewTip name={key === "all" ? `${label} · ${count}` : label} text={tip} />,
                };
              })}
            />
          </div>
        )}
      </div>
      <CliNoticeRow
        waitKey="cli-models"
        subject={side}
        since={cliSince}
        notice={cliNotice}
        failed={cliModels?.state !== "ready"}
      />
      <CliNoticeRow
        waitKey="cli-models:antigravity"
        since={antigravitySince}
        notice={antigravityNotice}
        failed={antigravityStopped || !cliModels || !!antigravityNotice}
      />
      <div ref={resultsRef} className="min-h-0 flex-1 overflow-x-hidden overflow-y-auto overscroll-contain edge-fade-y [--edge-fade-start:0px] pb-1">
        <div key={query ? "" : activeSection} className="model-view" data-slide={slide ?? undefined}>
        <div key={query} className="model-search-results">
          {visibleExtra && (
            <MenuItem
              selected
              label={rowName(visibleExtra)}
              payer={payerOf(visibleExtra)}
              icon={
                <ProviderLogo slug={modelLogoSlug(visibleExtra.value)} size={24} />
              }
              keepOpen
              onSelect={() => choose(visibleExtra.value)}
            />
          )}
          {freeConnect && (
            <div className="mx-2 mb-1 flex items-center gap-2 rounded-soft bg-accent/40 px-3 py-2 text-xs text-muted-foreground">
              <span className="min-w-0 flex-1">{msg("agent.model_menu.free_connect_hint")}</span>
              <button
                type="button"
                disabled={connecting}
                aria-busy={connecting}
                onClick={() => void connectOpenRouter()}
                onKeyDown={(e) => { if (e.key === "Tab") e.stopPropagation(); }}
                className="flex shrink-0 cursor-pointer items-center gap-1.5 rounded-soft px-2 py-1 font-medium text-primary press duration-150 hover:bg-primary/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-60 motion-reduce:transition-none"
              >
                {connecting ? <Spinner name="openrouter-connect" className="size-3.5" idle={<SignIn aria-hidden className="size-3.5" />} /> : <SignIn aria-hidden className="size-3.5" />}
                {msg("agent.model_menu.free_connect")}
              </button>
            </div>
          )}
          {sections.map(({ key, rows }) => {
            const ownKey = modelSource(rows[0]!) === "byok";
            // A key's header names the key, so it shows even alone.
            const header = sections.length > 1 || ownKey ? sectionHeader(rows[0]!) : null;
            const items = rows.map((m) => (
              <MenuItem
                key={m.value}
                selected={effectiveRow === m.value}
                label={rowName(m)}
                payer={payerOf(m) ?? m.service}
                icon={
                  // Own-key sections group by key, so each row also shows its model's lab.
                  header && !ownKey ? undefined : (
                    <ProviderLogo slug={modelLogoSlug(m.value)} size={24} />
                  )
                }
                // Only a managed row has catalog stats and an Artificial Analysis page.
                details={modelSource(m) === "managed" ? m : undefined}
                star={starOf(m)}
                keepOpen
                onSelect={() => (freeConnect ? void connectOpenRouter() : chooseRow(m))}
              />
            ));
            if (!header) return <React.Fragment key={key}>{items}</React.Fragment>;
            return (
              <div key={key} role="group" aria-label={header.label} className="model-section">
                <DropdownMenuLabel className="sticky top-0 z-10 flex items-center gap-2 bg-card px-3 pb-1.5 pt-3 text-base font-semibold text-foreground">
                  <ProviderLogo slug={header.slug} size={24} />
                  <span dir="ltr">{header.label}</span>
                </DropdownMenuLabel>
                {items}
              </div>
            );
          })}
          {(query || activeSection === "cli" ? notes : []).map((text) => (
            <p key={text} data-cli-note="" className="px-3 py-2 text-xs text-muted-foreground" dir="auto">
              {text}
            </p>
          ))}
          {!visibleExtra && visibleModels.length === 0 && (cliKnown || query) && (
            <div role="status" className="px-3 py-6 text-center text-sm">
              <p className="text-foreground">{msg("agent.model_menu.no_results")}</p>
              <p className="mt-1 text-xs text-muted-foreground">{msg("agent.model_menu.no_results_hint")}</p>
            </div>
          )}
        </div>
        </div>
      </div>
    </div>
  );

  const slider = (
    <EffortSlider
      ref={sliderRef}
      efforts={efforts}
      value={shownEffort}
      onChange={onEffortChange}
      modelName={
        effective && effectiveCli
          ? `${runCliLabel(effectiveCli)} · ${cliModelName(effective, displayName)}`
          : displayName
      }
      // The same look as the closed menu's button.
      modelLabel={
        effective && effectiveCli ? (
          <CliModelName
            cli={effectiveCli}
            model={effective}
            name={cliModelName(effective, displayName)}
            size={18}
            iconWhenTight
            className="font-medium text-foreground"
          />
        ) : effective ? (
          <span className="flex min-w-0 items-center gap-1 text-foreground" dir="ltr">
            <ProviderLogo slug={modelLogoSlug(effective)} size={18} />
            <span className="min-w-0 truncate font-medium">{displayName}</span>
          </span>
        ) : undefined
      }
      onPickModel={() => {
        if (!modelsOpen) {
          setSearch("");
          setSection(null);
          setSlide(null);
        }
        setModelsOpen((was) => !was);
      }}
      modelsOpen={modelsOpen}
      hintFor={effortHint}
      // An own-key model has no Skynet default effort to go back to.
      showReset={!ownKey}
      // Fast and Ultrafast are two speed tiers of one request, so choosing one clears the other.
      fast={
        fastShown
          ? {
              on: fast,
              price: fastCheck?.model === effective ? fastCheck.fastPrice : null,
              onChange: (on) => {
                onFastChange!(on);
                if (on && ultrafast) onUltrafastChange?.(false);
              },
            }
          : null
      }
      ultrafast={
        ultrafastShown
          ? {
              on: ultrafast,
              price: fastCheck?.model === effective ? fastCheck.ultrafastPrice : null,
              onChange: (on) => {
                onUltrafastChange!(on);
                if (on && fast) onFastChange?.(false);
              },
            }
          : null
      }
    />
  );

  return (
    <DropdownMenu
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (next) {
          setModelsOpen(noModels || !!cliNotice || !!antigravityNotice);
          setSearch("");
          setSection(null);
          setSlide(null);
        }
      }}
    >
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          disabled={blocked}
          aria-label={msg("agent.model_menu.label")}
          className={cn(
            "flex h-7 max-w-[110px] min-w-0 items-center gap-1 rounded-soft px-2 text-xs text-foreground sm:max-w-none [@media(hover:none)_and_(pointer:coarse)]:h-11",
            "cursor-pointer transition-colors hover:bg-accent/60",
            "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
            "disabled:pointer-events-none disabled:opacity-50",
            open && "bg-accent/60",
          )}
        >
          {effective && effectiveCli ? (
            <CliModelName
              cli={effectiveCli}
              model={effective}
              name={cliModelName(effective, displayName)}
              className="font-medium sm:max-w-72"
            />
          ) : (
            <>
              {effective && <ProviderLogo slug={modelLogoSlug(effective)} size={14} />}
              <span className="min-w-0 max-w-20 truncate font-medium sm:max-w-40" dir="ltr">
                {displayName}
              </span>
            </>
          )}
          {/* Codex-style chip: the effort reads as a lighter suffix after the
              model name ("gpt-5 High"), not a separated fragment. */}
          {/* With no model shown the request still sends the effort, so the chip names it too.
              A shown model with no effort control names none. */}
          {shownEffort && !(current && !supportsEffortSlider(current)) && (
            <span className="shrink-0 text-muted-foreground">
              {effortDisplay === "bars" && <EffortBars levels={efforts} level={shownEffort} />}
              <span className={cn(effortDisplay === "bars" && "sr-only")}>
                {effortLabel(shownEffort)}
              </span>
            </span>
          )}
          {/* The speed can cost more, so the chip names one that is not the model's default. */}
          {tier && <span className="shrink-0 text-muted-foreground" dir="auto">{tier}</span>}
          {((ultrafastShown && ultrafast) || (fastShown && fast)) && (
            <span
              role="img"
              aria-label={msg(ultrafast ? "agent.model_menu.ultrafast_on" : "agent.model_menu.fast_on")}
              className="shrink-0 text-primary"
            >
              <SpeedBolts ultrafast={ultrafastShown && ultrafast} filled />
            </span>
          )}
          <CaretUp
            className={cn(
              "size-3 shrink-0 text-muted-foreground transition-transform duration-200 motion-reduce:transition-none",
              open && "rotate-180",
            )}
          />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        // The trigger sits at the inline end of the composer row, so the menu grows toward the start.
        align="end"
        side="top"
        sideOffset={6}
        classic
        className="model-panel w-80 gap-0 rounded-[16px] overflow-visible p-0"
        onEscapeKeyDown={(e) => {
          if (!modelsOpen) return;
          e.preventDefault();
          if (search) {
            clearSearch();
            return;
          }
          setModelsOpen(false);
          requestAnimationFrame(focusPanel);
        }}
        onFocus={(e) => {
          if (e.target === e.currentTarget && !modelsOpen) focusPanel();
        }}
      >
        <Collapsible.Root
          open={modelsOpen}
          className="model-list absolute inset-x-0 bottom-full overflow-hidden rounded-t-[16px] border border-b-0 border-border bg-card"
        >
          <Collapsible.Content className="model-fold overflow-hidden" inert={!modelsOpen}>
            <div className="border-b border-border/60">{modelRows}</div>
          </Collapsible.Content>
        </Collapsible.Root>
        {slider}
        {effective && !!current?.options?.length && <ModelOptions model={effective} options={current.options} />}
        {context && (
          <div
            className="flex items-center justify-between gap-3 border-t border-border/60 px-3 py-2"
            // Radix menus trap Tab; the switch passes it on like the search field does.
            onKeyDown={(e) => { if (e.key === "Tab") e.stopPropagation(); }}
          >
            <span aria-hidden className="text-xs text-muted-foreground">
              {msg("agent.model_menu.context")}
            </span>
            <Segmented
              size="sm"
              value={effective}
              onChange={pick}
              label={msg("agent.model_menu.context")}
              options={[
                { value: context.base, label: "200K" },
                { value: context.long, label: "1M" },
              ]}
            />
          </div>
        )}
        {accounts && (
          <div role="group" aria-label={msg("localUsage.account")} className="border-t border-border/60 py-1">
            <p aria-hidden className="px-3 pt-1 text-xs text-muted-foreground">
              {msg("localUsage.account")}
            </p>
            <div className="max-h-40 overflow-y-auto">
              {accounts.rows.map((row) => (
                <MenuItem
                  key={row.id}
                  selected={row.id === accounts.current}
                  icon={row.color && <ColorDot color={row.color} />}
                  label={[
                    row.name,
                    row.paused && msg("cli_accounts.paused"),
                    row.continues && msg("cli_accounts.menu.continues"),
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                  // The switch note shows under the rows, so the menu stays open to say it.
                  keepOpen
                  dir="auto"
                  disabled={row.disabled}
                  onSelect={() => accounts.onPick(row.id)}
                />
              ))}
            </div>
            {accounts.note && (
              <p role="status" className="px-3 py-1 text-xs text-muted-foreground">
                {accounts.note}
              </p>
            )}
            {accounts.onRetry && (
              <DropdownMenuItem
                className="rounded-none px-3 text-sm transition-colors hover:bg-accent data-[highlighted]:bg-accent duration-150 motion-reduce:transition-none"
                onSelect={(event) => {
                  // The menu stays open to show the accounts.
                  event.preventDefault();
                  accounts.onRetry?.();
                }}
              >
                <ArrowClockwise aria-hidden className="size-4 shrink-0" />
                {msg("local_providers.retry")}
              </DropdownMenuItem>
            )}
            <DropdownMenuItem
              className="rounded-none px-3 text-sm transition-colors hover:bg-accent data-[highlighted]:bg-accent duration-150 motion-reduce:transition-none"
              onSelect={() => {
                setOpen(false);
                accounts.onManage();
              }}
            >
              <UserCircle aria-hidden className="size-4 shrink-0" />
              {msg("cli_accounts.menu.manage")}
            </DropdownMenuItem>
          </div>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
});

const cliOfRow = (row: CatalogModel) =>
  modelSource(row) === "cli" ? hostCliProvider(row.value) : null;

/** `names` as one list of words in the app's language. */
const nameList = (names: readonly string[]) =>
  new Intl.ListFormat(getActiveIntlLocale(), { style: "long", type: "conjunction" }).format(names);

/** The local engine gives a chat's tool server to every CLI but these (`_NO_TOOL_SERVER` in the backend). */
const NO_APP_TOOLS = ["muse", "pi"];

/** The lines that say what the list of a CLI lacks. A search shows only the models it finds. */
function cliNoteLines({ cli, unavailable, needsUpdate }: CliModelNote, query: string): string[] {
  const models = needsUpdate.filter(({ id, name }) => `${id} ${name}`.toLocaleLowerCase().includes(query));
  const [version] = models
    .map((model) => model.minVersion.replace(/^v/, ""))
    .sort((a, b) => b.localeCompare(a, "en", { numeric: true }));
  return [
    ...(version
      ? [msg("agent.model_menu.needs_update", { cli: runCliLabel(cli), version, models: nameList(models.map(({ name }) => name)) })]
      : []),
    ...(query ? [] : unavailable.map((service) => msg("agent.model_menu.service_unavailable", { service, cli: runCliLabel(cli) }))),
  ];
}

/** The rows to show. A hidden model stays in `available`, so a chat that uses it keeps it. */
function useArrangedRows(available: CatalogModel[], effective: string | null) {
  const clis = React.useMemo(
    () => [...new Set(available.flatMap((m) => cliOfRow(m) ?? []))],
    [available],
  );
  const prefs = useCliModelPrefs(clis);
  const listed = React.useMemo(
    () => arrangeCliModels(available, cliOfRow, prefs, effective),
    [available, prefs, effective],
  );
  return {
    listed,
    effectiveRow: effective && menuRowValue(effective, available),
    context: contextChoice(effective, available),
    isFavorite: (row: CatalogModel) =>
      !!prefs.get(cliOfRow(row) ?? "")?.favoriteModels.includes(cliModelId(row.value)),
    /** Absent until they are known: a change before that would drop the saved ones. */
    favoritesOf: (cli: string) => prefs.get(cli)?.favoriteModels,
  };
}

/**
 * Split rows into sections in first-seen order: one per saved key for
 * own-key rows, one per CLI for CLI rows, one per lab for the rest. The order keeps the default
 * model's section first.
 */
export function modelSections(rows: readonly CatalogModel[]): Array<{ key: string; rows: CatalogModel[] }> {
  const sections = new Map<string, CatalogModel[]>();
  for (const row of rows) {
    const key =
      modelSource(row) === "byok"
        ? `key:${row.byok_provider}`
        : modelSource(row) === "cli"
          ? `cli:${hostCliProvider(row.value)}`
          : `lab:${modelProviderSlug(row.value)}`;
    sections.set(key, [...(sections.get(key) ?? []), row]);
  }
  return [...sections].map(([key, rows]) => ({ key, rows }));
}

function sectionHeader(first: CatalogModel): { label: string; slug: string } {
  if (modelSource(first) === "byok") {
    return {
      label: msg("agent.model_menu.key_group", { provider: ownKeyName(first) }),
      slug: ownKeyLogo(first),
    };
  }
  const cli = modelSource(first) === "cli" ? hostCliProvider(first.value) : null;
  if (cli) return { label: runCliLabel(cli), slug: cli };
  const slug = modelProviderSlug(first.value);
  return { label: modelLabName(slug), slug };
}

// A click or key on the row's stats must not pick the row or close the menu.
const isRowTip = (target: EventTarget) =>
  target instanceof Element && target.closest("[data-row-tip]") !== null;

const stopRowEvent = (e: React.SyntheticEvent) => e.stopPropagation();

type RowStar = { on: boolean; label: string; toggle: () => void };

function MenuItem({
  selected,
  label,
  payer,
  icon,
  details,
  star,
  onSelect,
  disabled = false,
  keepOpen = false,
  dir = "ltr",
}: {
  selected: boolean;
  label: React.ReactNode;
  /** Who pays for the model or the service that runs it, as a second line; absent where that is clear. */
  payer?: string;
  icon?: React.ReactNode;
  /** A managed row's catalog entry: the row shows its stats tip and Artificial Analysis link. */
  details?: CatalogModel;
  /** The favorite button of a CLI's model. */
  star?: RowStar;
  onSelect: () => void;
  disabled?: boolean;
  /** Keeps the menu open after the pick. */
  keepOpen?: boolean;
  /** Model ids are latin so rows default LTR; localized rows pass ``auto``. */
  dir?: "ltr" | "auto";
}) {
  return (
    <DropdownMenuItem
      disabled={disabled}
      onSelect={(e) => {
        if (keepOpen) e.preventDefault();
        onSelect();
      }}
      // Radix menus trap Tab; from the row it goes to the star.
      onKeyDown={star && ((e) => { if (e.key === "Tab") e.stopPropagation(); })}
      data-current={selected || undefined}
      className="rounded-none px-3 transition-colors hover:bg-accent data-[highlighted]:bg-accent duration-150 motion-reduce:transition-none"
    >
      {icon}
      <span className="flex min-w-0 flex-1 flex-col">
        <span
          className={cn("truncate text-base text-foreground", selected && "font-medium")}
          dir={dir}
        >
          {label}
        </span>
        {payer && (
          <span className="truncate text-start text-xs text-muted-foreground" dir="auto">
            {payer}
          </span>
        )}
      </span>
      {details && (
        <span
          className="flex shrink-0 items-center gap-0.5"
          onClick={stopRowEvent}
          onPointerDown={stopRowEvent}
          onPointerUp={stopRowEvent}
          onPointerMove={stopRowEvent}
          onPointerOut={stopRowEvent}
          onKeyDown={stopRowEvent}
          data-row-tip=""
        >
          <ModelDetailsTip model={details} />
        </span>
      )}
      {star && (
        <button
          type="button"
          data-row-tip=""
          aria-label={star.label}
          aria-pressed={star.on}
          title={star.label}
          onClick={(e) => { e.stopPropagation(); star.toggle(); }}
          onPointerDown={stopRowEvent}
          onPointerUp={stopRowEvent}
          onKeyDown={(e) => { if (["Tab", "Enter", " "].includes(e.key)) e.stopPropagation(); }}
          className={cn(
            "flex size-7 shrink-0 cursor-pointer items-center justify-center rounded-soft press focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
            star.on ? "text-primary" : "text-muted-foreground hover:text-foreground",
          )}
        >
          <Star aria-hidden className={cn("size-4", star.on && "fill-current")} />
        </button>
      )}
      <Check className={cn("size-4 shrink-0 text-primary", !selected && "invisible")} />
    </DropdownMenuItem>
  );
}
