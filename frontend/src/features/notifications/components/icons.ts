import {
  AppleLogo,
  Check,
  DeviceMobile,
  Envelope,
  type FillableIcon,
  GoogleChromeLogo,
  Hourglass,
  type Icon,
  Megaphone,
  ShareNetwork,
  SlackLogo,
  Tray,
  Trophy,
  Wallet,
  XCircle,
} from "@/shared/ui/icons";
import type { NotificationEventType } from "@/shared/lib/api";

import type { GridChannel } from "../lib/catalog";

export const EVENT_ICONS: Record<NotificationEventType, Icon> = {
  budget_near: Wallet,
  failed: XCircle,
  finished: Check,
  new_best: Trophy,
  stuck: Hourglass,
  shared: ShareNetwork,
  product_news: Megaphone,
  phone_paired: DeviceMobile,
};

export const CHANNEL_ICONS: Record<GridChannel, FillableIcon> = {
  inbox: Tray,
  email: Envelope,
  chrome: GoogleChromeLogo,
  slack: SlackLogo,
  ios: DeviceMobile,
  macos: AppleLogo,
};
