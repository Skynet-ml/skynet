/**
 * App-wide icon set — Phosphor icons, server-safe and bold by default.
 *
 * Every icon renders through Phosphor's stateless SSR base, which reads no React
 * context. That is what makes them safe to import from Server Components: the
 * package's default entry builds an `IconContext` via `createContext` with no
 * "use client" directive, so it crashes the moment a Server Component evaluates
 * it under the `react-server` condition.
 *
 * Phosphor's own icon modules hold six weights each. The app draws bold, and
 * fill for a few icons, so "./icon-glyphs" holds only those paths. To add an
 * icon or a weight, see scripts/generate-icon-glyphs.mjs.
 *
 * The default is `bold`: thicker strokes stay crisp at the 14-16px sizes the UI
 * draws at, where thin strokes anti-alias into a soft, "pixelated" look.
 *
 * Import icons from "@/shared/ui/icons".
 */
import { forwardRef, createElement, type ForwardRefExoticComponent } from "react";
import type { IconProps as PhosphorProps, IconWeight } from "@phosphor-icons/react";
import SSRBase from "@phosphor-icons/react/dist/lib/SSRBase";
import {
  AppWindowBold,
  AppleLogoBold,
  AppleLogoFill,
  ArchiveBold,
  ArrowBendDownRightBold,
  ArrowClockwiseBold,
  ArrowCounterClockwiseBold,
  ArrowDownBold,
  ArrowLeftBold,
  ArrowLineRightBold,
  ArrowRightBold,
  ArrowSquareOutBold,
  ArrowUpBold,
  ArrowUUpLeftBold,
  ArrowUpRightBold,
  ArrowsClockwiseBold,
  ArrowsDownUpBold,
  ArrowsInBold,
  ArrowsInLineVerticalBold,
  ArrowsInSimpleBold,
  ArrowsOutBold,
  ArrowsOutLineVerticalBold,
  ArrowsSplitBold,
  AsteriskBold,
  AtBold,
  BellBold,
  BellSlashBold,
  BinaryBold,
  BookOpenBold,
  BookOpenTextBold,
  BookmarkSimpleBold,
  BooksBold,
  BracketsCurlyBold,
  BrainBold,
  CalendarBlankBold,
  CalendarDotsBold,
  CardsBold,
  CaretDownBold,
  CaretLeftBold,
  CaretRightBold,
  CaretUpBold,
  ChartBarBold,
  ChartLineUpBold,
  ChatCenteredDotsBold,
  ChatCenteredDotsFill,
  ChatTextBold,
  ChatsCircleBold,
  ChatsCircleFill,
  CircleNotchBold,
  CheckCircleBold,
  CheckCircleFill,
  ChecksBold,
  ClockBold,
  ClockCountdownBold,
  ClockCounterClockwiseBold,
  CodeBold,
  CoinsBold,
  ColumnsBold,
  CompassBold,
  ComputerTowerBold,
  CompassFill,
  CopyBold,
  CopySimpleBold,
  PowerBold,
  CpuBold,
  CreditCardBold,
  CrosshairBold,
  CrownBold,
  CubeBold,
  CubeTransparentBold,
  CursorTextBold,
  DatabaseBold,
  DatabaseFill,
  CloudBold,
  CloudArrowDownBold,
  CloudArrowUpBold,
  DesktopBold,
  DeviceMobileBold,
  DeviceMobileFill,
  DevicesBold,
  DiceFiveBold,
  DotsSixVerticalBold,
  DotsThreeBold,
  DownloadSimpleBold,
  EngineBold,
  EngineFill,
  EnvelopeBold,
  EnvelopeFill,
  EnvelopeOpenBold,
  EraserBold,
  ExportBold,
  EyeBold,
  EyeSlashBold,
  FadersHorizontalBold,
  FadersHorizontalFill,
  FastForwardBold,
  FeatherBold,
  FileBold,
  FileCBold,
  FileCppBold,
  FileCssBold,
  FileCsvBold,
  FileDocBold,
  FileHtmlBold,
  FileImageBold,
  FileJsBold,
  FileLockBold,
  FileMdBold,
  FilePdfBold,
  FilePyBold,
  FileRsBold,
  FileSqlBold,
  FileSvgBold,
  FileTsBold,
  FileTsxBold,
  FileTxtBold,
  FileZipBold,
  FileCodeBold,
  FileMagnifyingGlassBold,
  FileTextBold,
  FileXlsBold,
  FingerprintBold,
  FlagBold,
  FlagCheckeredBold,
  FloppyDiskBold,
  FlowArrowBold,
  FolderBold,
  FolderDashedBold,
  FolderOpenBold,
  FoldersBold,
  GoogleChromeLogoBold,
  GoogleChromeLogoFill,
  GraduationCapBold,
  GraduationCapFill,
  HighlighterBold,
  ListBulletsBold,
  ListBulletsFill,
  FolderPlusBold,
  FunnelBold,
  FunnelSimpleBold,
  FunnelSimpleFill,
  FunnelXBold,
  GaugeBold,
  GaugeFill,
  GearBold,
  GearSixBold,
  GiftBold,
  GitBranchBold,
  GitCommitBold,
  GitDiffBold,
  GitMergeBold,
  GithubLogoBold,
  GitlabLogoBold,
  GitPullRequestBold,
  LinkSimpleBold,
  LinuxLogoBold,
  PaletteBold,
  TextBBold,
  TextHOneBold,
  TextHTwoBold,
  TextHThreeBold,
  TextItalicBold,
  LinkBreakBold,
  ListNumbersBold,
  GlobeBold,
  GridFourBold,
  HardDriveBold,
  HardDrivesBold,
  HandPointingBold,
  HashBold,
  HeadphonesBold,
  HourglassBold,
  HouseBold,
  HouseFill,
  ImageBold,
  InfoBold,
  KeyBold,
  KeyboardBold,
  LaptopBold,
  LightbulbBold,
  LightbulbFill,
  LightningBold,
  LightningFill,
  ListBold,
  ListChecksBold,
  LockBold,
  LockKeyBold,
  MagicWandBold,
  MagnifyingGlassBold,
  MagnifyingGlassMinusBold,
  MagnifyingGlassPlusBold,
  MegaphoneBold,
  MicrophoneBold,
  MinusBold,
  MinusCircleBold,
  MoonBold,
  PackageBold,
  PaperPlaneTiltBold,
  PaperPlaneTiltFill,
  ParagraphBold,
  PauseBold,
  PauseFill,
  PencilSimpleBold,
  PencilSimpleLineBold,
  PlayBold,
  PlayFill,
  PlayPauseBold,
  PlugBold,
  PlusBold,
  PlusMinusBold,
  PulseBold,
  PushPinBold,
  PushPinSlashBold,
  RepeatBold,
  RobotBold,
  RocketLaunchBold,
  RowsBold,
  RowsPlusBottomBold,
  RowsPlusTopBold,
  ScrollBold,
  SealCheckBold,
  ShapesBold,
  ShareNetworkBold,
  ShieldBold,
  ShieldCheckBold,
  ShieldCheckFill,
  ShieldSlashBold,
  ShuffleBold,
  SidebarSimpleBold,
  SignInBold,
  SignOutBold,
  SkipBackBold,
  SlackLogoBold,
  SlackLogoFill,
  SlidersHorizontalBold,
  SortAscendingBold,
  SortDescendingBold,
  SparkleBold,
  SpeakerHighBold,
  SpeakerSlashBold,
  SquareBold,
  SquareFill,
  SquaresFourBold,
  StackBold,
  StarBold,
  StorefrontBold,
  SunBold,
  TableBold,
  TagBold,
  TargetBold,
  TerminalBold,
  TerminalWindowBold,
  TextAlignLeftBold,
  TextAaBold,
  TextTBold,
  ThermometerBold,
  TimerBold,
  TranslateBold,
  TrashBold,
  TrayBold,
  TrayFill,
  TreeStructureBold,
  TreeViewBold,
  TrendUpBold,
  TrophyBold,
  UploadSimpleBold,
  UserBold,
  UserMinusBold,
  UserCircleBold,
  UserCircleFill,
  UserPlusBold,
  UsersBold,
  WalletBold,
  WarningBold,
  WarningCircleBold,
  WarningOctagonBold,
  WindowsLogoBold,
  WrenchBold,
  XBold,
  XCircleBold,
  XCircleFill,
  XSquareBold,
} from "./icon-glyphs";

type WeightProps<Weight> = Omit<PhosphorProps, "weight"> & { weight?: Weight };
export type IconProps = WeightProps<"bold">;
/** An icon in bold only. Another weight is a type error, because its path is not in the bundle. */
export type Icon = ForwardRefExoticComponent<IconProps>;
/** An icon that also has the "fill" weight. */
export type FillableIcon = ForwardRefExoticComponent<WeightProps<"bold" | "fill">>;

function drawn(name: string, paths: { bold: string; fill?: string }, attributes?: object): FillableIcon {
  const weights = new Map(
    Object.entries(paths).map(([weight, d]) => [weight as IconWeight, createElement("path", { d })]),
  );
  const Drawn: FillableIcon = forwardRef(({ weight = "bold", ...props }, ref) =>
    createElement(SSRBase, { ref, weight, ...attributes, ...props, weights }),
  );
  Drawn.displayName = `${name}Icon`;
  return Drawn;
}

function bold(name: string, path: string): Icon {
  return drawn(name, { bold: path });
}

function fillable(name: string, path: string, fill: string): FillableIcon {
  return drawn(name, { bold: path, fill });
}

/** Like `bold`, for the X and - icons: globals.css keeps them from moving on hover, whatever their button does. */
function still(name: string, path: string, fill: string): FillableIcon;
function still(name: string, path: string): Icon;
function still(name: string, path: string, fill?: string): Icon {
  return drawn(name, { bold: path, fill }, { "data-still-icon": "" });
}

export const AppWindow = /* @__PURE__ */ bold("AppWindow", AppWindowBold);
export const AppleLogo = /* @__PURE__ */ fillable("AppleLogo", AppleLogoBold, AppleLogoFill);
export const Archive = /* @__PURE__ */ bold("Archive", ArchiveBold);
export const ArrowBendDownRight = /* @__PURE__ */ bold("ArrowBendDownRight", ArrowBendDownRightBold);
export const ArrowClockwise = /* @__PURE__ */ bold("ArrowClockwise", ArrowClockwiseBold);
export const ArrowCounterClockwise = /* @__PURE__ */ bold("ArrowCounterClockwise", ArrowCounterClockwiseBold);
export const ArrowDown = /* @__PURE__ */ bold("ArrowDown", ArrowDownBold);
export const ArrowLeft = /* @__PURE__ */ bold("ArrowLeft", ArrowLeftBold);
export const ArrowLineRight = /* @__PURE__ */ bold("ArrowLineRight", ArrowLineRightBold);
export const ArrowRight = /* @__PURE__ */ bold("ArrowRight", ArrowRightBold);
export const ArrowSquareOut = /* @__PURE__ */ bold("ArrowSquareOut", ArrowSquareOutBold);
export const ArrowUp = /* @__PURE__ */ bold("ArrowUp", ArrowUpBold);
export const ArrowUUpLeft = /* @__PURE__ */ bold("ArrowUUpLeft", ArrowUUpLeftBold);
export const ArrowUpRight = /* @__PURE__ */ bold("ArrowUpRight", ArrowUpRightBold);
export const ArrowsClockwise = /* @__PURE__ */ bold("ArrowsClockwise", ArrowsClockwiseBold);
export const ArrowsDownUp = /* @__PURE__ */ bold("ArrowsDownUp", ArrowsDownUpBold);
export const ArrowsIn = /* @__PURE__ */ bold("ArrowsIn", ArrowsInBold);
export const ArrowsInLineVertical = /* @__PURE__ */ bold("ArrowsInLineVertical", ArrowsInLineVerticalBold);
export const ArrowsInSimple = /* @__PURE__ */ bold("ArrowsInSimple", ArrowsInSimpleBold);
export const ArrowsOut = /* @__PURE__ */ bold("ArrowsOut", ArrowsOutBold);
export const ArrowsOutLineVertical = /* @__PURE__ */ bold("ArrowsOutLineVertical", ArrowsOutLineVerticalBold);
export const ArrowsSplit = /* @__PURE__ */ bold("ArrowsSplit", ArrowsSplitBold);
export const Asterisk = /* @__PURE__ */ bold("Asterisk", AsteriskBold);
export const At = /* @__PURE__ */ bold("At", AtBold);
export const Bell = /* @__PURE__ */ bold("Bell", BellBold);
export const BellSlash = /* @__PURE__ */ bold("BellSlash", BellSlashBold);
export const Binary = /* @__PURE__ */ bold("Binary", BinaryBold);
export const BookOpen = /* @__PURE__ */ bold("BookOpen", BookOpenBold);
export const BookOpenText = /* @__PURE__ */ bold("BookOpenText", BookOpenTextBold);
export const BookmarkSimple = /* @__PURE__ */ bold("BookmarkSimple", BookmarkSimpleBold);
export const Books = /* @__PURE__ */ bold("Books", BooksBold);
export const BracketsCurly = /* @__PURE__ */ bold("BracketsCurly", BracketsCurlyBold);
export const Brain = /* @__PURE__ */ bold("Brain", BrainBold);
export const CalendarBlank = /* @__PURE__ */ bold("CalendarBlank", CalendarBlankBold);
export const CalendarDots = /* @__PURE__ */ bold("CalendarDots", CalendarDotsBold);
export const Cards = /* @__PURE__ */ bold("Cards", CardsBold);
export const CaretDown = /* @__PURE__ */ bold("CaretDown", CaretDownBold);
export const CaretLeft = /* @__PURE__ */ bold("CaretLeft", CaretLeftBold);
export const CaretRight = /* @__PURE__ */ bold("CaretRight", CaretRightBold);
export const CaretUp = /* @__PURE__ */ bold("CaretUp", CaretUpBold);
export const ChartBar = /* @__PURE__ */ bold("ChartBar", ChartBarBold);
export const ChartLineUp = /* @__PURE__ */ bold("ChartLineUp", ChartLineUpBold);
export const ChatCenteredDots = /* @__PURE__ */ fillable("ChatCenteredDots", ChatCenteredDotsBold, ChatCenteredDotsFill);
export const ChatText = /* @__PURE__ */ bold("ChatText", ChatTextBold);
export const ChatsCircle = /* @__PURE__ */ fillable("ChatsCircle", ChatsCircleBold, ChatsCircleFill);
export const CircleNotch = /* @__PURE__ */ bold("CircleNotch", CircleNotchBold);
export const CHECK_PATH = "M4.75 12.5L9.5 17.25L19.25 6.75";
export const CHECK_STROKE = 1.75;
// The Hairline check, Skynet's own mark for "done": one thin stroke. The Mac app's startup timeline keeps the older Feather check.
export const Check: Icon = /* @__PURE__ */ forwardRef<SVGSVGElement, IconProps>(function Check(
  { size = "1em", color = "currentColor", weight: _weight, mirrored: _mirrored, alt: _alt, ...props },
  ref,
) {
  return createElement(
    "svg",
    {
      ref,
      xmlns: "http://www.w3.org/2000/svg",
      width: size,
      height: size,
      viewBox: "0 0 24 24",
      fill: "none",
      stroke: color,
      strokeLinecap: "round",
      strokeLinejoin: "round",
      ...props,
    },
    createElement("path", { d: CHECK_PATH, strokeWidth: CHECK_STROKE }),
  );
});
export const CheckCircle = /* @__PURE__ */ fillable("CheckCircle", CheckCircleBold, CheckCircleFill);
export const Checks = /* @__PURE__ */ bold("Checks", ChecksBold);
export const Clock = /* @__PURE__ */ bold("Clock", ClockBold);
export const ClockCountdown = /* @__PURE__ */ bold("ClockCountdown", ClockCountdownBold);
export const ClockCounterClockwise = /* @__PURE__ */ bold("ClockCounterClockwise", ClockCounterClockwiseBold);
export const Code = /* @__PURE__ */ bold("Code", CodeBold);
export const Coins = /* @__PURE__ */ bold("Coins", CoinsBold);
export const Columns = /* @__PURE__ */ bold("Columns", ColumnsBold);
export const Compass = /* @__PURE__ */ fillable("Compass", CompassBold, CompassFill);
export const ComputerTower = /* @__PURE__ */ bold("ComputerTower", ComputerTowerBold);
export const Copy = /* @__PURE__ */ bold("Copy", CopyBold);
export const CopySimple = /* @__PURE__ */ bold("CopySimple", CopySimpleBold);
export const Power = /* @__PURE__ */ bold("Power", PowerBold);
export const Cpu = /* @__PURE__ */ bold("Cpu", CpuBold);
export const CreditCard = /* @__PURE__ */ bold("CreditCard", CreditCardBold);
export const Crosshair = /* @__PURE__ */ bold("Crosshair", CrosshairBold);
export const Crown = /* @__PURE__ */ bold("Crown", CrownBold);
export const Cube = /* @__PURE__ */ bold("Cube", CubeBold);
export const CubeTransparent = /* @__PURE__ */ bold("CubeTransparent", CubeTransparentBold);
export const CursorText = /* @__PURE__ */ bold("CursorText", CursorTextBold);
export const Database = /* @__PURE__ */ fillable("Database", DatabaseBold, DatabaseFill);
export const Cloud = /* @__PURE__ */ bold("Cloud", CloudBold);
export const CloudArrowDown = /* @__PURE__ */ bold("CloudArrowDown", CloudArrowDownBold);
export const CloudArrowUp = /* @__PURE__ */ bold("CloudArrowUp", CloudArrowUpBold);
export const Desktop = /* @__PURE__ */ bold("Desktop", DesktopBold);
export const DeviceMobile = /* @__PURE__ */ fillable("DeviceMobile", DeviceMobileBold, DeviceMobileFill);
export const Devices = /* @__PURE__ */ bold("Devices", DevicesBold);
export const DiceFive = /* @__PURE__ */ bold("DiceFive", DiceFiveBold);
export const DotsSixVertical = /* @__PURE__ */ bold("DotsSixVertical", DotsSixVerticalBold);
export const DotsThree = /* @__PURE__ */ bold("DotsThree", DotsThreeBold);
export const DownloadSimple = /* @__PURE__ */ bold("DownloadSimple", DownloadSimpleBold);
export const Engine = /* @__PURE__ */ fillable("Engine", EngineBold, EngineFill);
export const Envelope = /* @__PURE__ */ fillable("Envelope", EnvelopeBold, EnvelopeFill);
export const EnvelopeOpen = /* @__PURE__ */ bold("EnvelopeOpen", EnvelopeOpenBold);
export const Eraser = /* @__PURE__ */ bold("Eraser", EraserBold);
export const Export = /* @__PURE__ */ bold("Export", ExportBold);
export const Eye = /* @__PURE__ */ bold("Eye", EyeBold);
export const EyeSlash = /* @__PURE__ */ bold("EyeSlash", EyeSlashBold);
export const FadersHorizontal = /* @__PURE__ */ fillable("FadersHorizontal", FadersHorizontalBold, FadersHorizontalFill);
export const FastForward = /* @__PURE__ */ bold("FastForward", FastForwardBold);
export const Feather = /* @__PURE__ */ bold("Feather", FeatherBold);
export const File = /* @__PURE__ */ bold("File", FileBold);
export const FileC = /* @__PURE__ */ bold("FileC", FileCBold);
export const FileCpp = /* @__PURE__ */ bold("FileCpp", FileCppBold);
export const FileCss = /* @__PURE__ */ bold("FileCss", FileCssBold);
export const FileCsv = /* @__PURE__ */ bold("FileCsv", FileCsvBold);
export const FileDoc = /* @__PURE__ */ bold("FileDoc", FileDocBold);
export const FileHtml = /* @__PURE__ */ bold("FileHtml", FileHtmlBold);
export const FileImage = /* @__PURE__ */ bold("FileImage", FileImageBold);
export const FileJs = /* @__PURE__ */ bold("FileJs", FileJsBold);
export const FileLock = /* @__PURE__ */ bold("FileLock", FileLockBold);
export const FileMd = /* @__PURE__ */ bold("FileMd", FileMdBold);
export const FilePdf = /* @__PURE__ */ bold("FilePdf", FilePdfBold);
export const FilePy = /* @__PURE__ */ bold("FilePy", FilePyBold);
export const FileRs = /* @__PURE__ */ bold("FileRs", FileRsBold);
export const FileSql = /* @__PURE__ */ bold("FileSql", FileSqlBold);
export const FileSvg = /* @__PURE__ */ bold("FileSvg", FileSvgBold);
export const FileTs = /* @__PURE__ */ bold("FileTs", FileTsBold);
export const FileTsx = /* @__PURE__ */ bold("FileTsx", FileTsxBold);
export const FileTxt = /* @__PURE__ */ bold("FileTxt", FileTxtBold);
export const FileZip = /* @__PURE__ */ bold("FileZip", FileZipBold);
export const FileCode = /* @__PURE__ */ bold("FileCode", FileCodeBold);
export const FileMagnifyingGlass = /* @__PURE__ */ bold("FileMagnifyingGlass", FileMagnifyingGlassBold);
export const FileText = /* @__PURE__ */ bold("FileText", FileTextBold);
export const FileXls = /* @__PURE__ */ bold("FileXls", FileXlsBold);
export const Fingerprint = /* @__PURE__ */ bold("Fingerprint", FingerprintBold);
export const Flag = /* @__PURE__ */ bold("Flag", FlagBold);
export const FlagCheckered = /* @__PURE__ */ bold("FlagCheckered", FlagCheckeredBold);
export const FloppyDisk = /* @__PURE__ */ bold("FloppyDisk", FloppyDiskBold);
export const FlowArrow = /* @__PURE__ */ bold("FlowArrow", FlowArrowBold);
export const Folder = /* @__PURE__ */ bold("Folder", FolderBold);
export const FolderDashed = /* @__PURE__ */ bold("FolderDashed", FolderDashedBold);
export const FolderOpen = /* @__PURE__ */ bold("FolderOpen", FolderOpenBold);
export const Folders = /* @__PURE__ */ bold("Folders", FoldersBold);
export const GoogleChromeLogo = /* @__PURE__ */ fillable("GoogleChromeLogo", GoogleChromeLogoBold, GoogleChromeLogoFill);
export const GraduationCap = /* @__PURE__ */ fillable("GraduationCap", GraduationCapBold, GraduationCapFill);
export const Highlighter = /* @__PURE__ */ bold("Highlighter", HighlighterBold);
export const ListBullets = /* @__PURE__ */ fillable("ListBullets", ListBulletsBold, ListBulletsFill);
export const FolderPlus = /* @__PURE__ */ bold("FolderPlus", FolderPlusBold);
export const Funnel = /* @__PURE__ */ bold("Funnel", FunnelBold);
export const FunnelSimple = /* @__PURE__ */ fillable("FunnelSimple", FunnelSimpleBold, FunnelSimpleFill);
export const FunnelX = /* @__PURE__ */ bold("FunnelX", FunnelXBold);
export const Gauge = /* @__PURE__ */ fillable("Gauge", GaugeBold, GaugeFill);
export const Gear = /* @__PURE__ */ bold("Gear", GearBold);
export const GearSix = /* @__PURE__ */ bold("GearSix", GearSixBold);
export const Gift = /* @__PURE__ */ bold("Gift", GiftBold);
export const GitBranch = /* @__PURE__ */ bold("GitBranch", GitBranchBold);
export const GitCommit = /* @__PURE__ */ bold("GitCommit", GitCommitBold);
// The fork action draws one line that curves into two arrows, not the git fork
// glyph. Phosphor has no such icon, so it uses the bold weight's 256 grid and stroke.
export const GitFork: Icon = /* @__PURE__ */ (() => {
  const Fork = forwardRef<SVGSVGElement, IconProps>(({ size = "1em", color = "currentColor", weight: _weight, mirrored, children, ...props }, ref) =>
    createElement(
      "svg",
      { ref, xmlns: "http://www.w3.org/2000/svg", width: size, height: size, viewBox: "0 0 256 256", fill: "none", stroke: color, strokeWidth: 24, strokeLinecap: "round", strokeLinejoin: "round", transform: mirrored ? "scale(-1, 1)" : undefined, ...props },
      children,
      createElement("path", { d: "M32 128h48c48 0 56-64 128-64M80 128c48 0 56 64 128 64" }),
      createElement("path", { d: "M184 32l32 32-32 32M184 160l32 32-32 32" }),
    ),
  );
  Fork.displayName = "GitFork";
  return Fork as Icon;
})();
export const GitDiff = /* @__PURE__ */ bold("GitDiff", GitDiffBold);
export const GitMerge = /* @__PURE__ */ bold("GitMerge", GitMergeBold);
export const GithubLogo = /* @__PURE__ */ bold("GithubLogo", GithubLogoBold);
export const GitlabLogo = /* @__PURE__ */ bold("GitlabLogo", GitlabLogoBold);
export const GitPullRequest = /* @__PURE__ */ bold("GitPullRequest", GitPullRequestBold);
export const LinkSimple = /* @__PURE__ */ bold("LinkSimple", LinkSimpleBold);
export const Palette = /* @__PURE__ */ bold("Palette", PaletteBold);
export const TextB = /* @__PURE__ */ bold("TextB", TextBBold);
export const TextHOne = /* @__PURE__ */ bold("TextHOne", TextHOneBold);
export const TextHTwo = /* @__PURE__ */ bold("TextHTwo", TextHTwoBold);
export const TextHThree = /* @__PURE__ */ bold("TextHThree", TextHThreeBold);
export const TextItalic = /* @__PURE__ */ bold("TextItalic", TextItalicBold);
export const LinkBreak = /* @__PURE__ */ bold("LinkBreak", LinkBreakBold);
export const ListNumbers = /* @__PURE__ */ bold("ListNumbers", ListNumbersBold);
export const Globe = /* @__PURE__ */ bold("Globe", GlobeBold);
export const GridFour = /* @__PURE__ */ bold("GridFour", GridFourBold);
export const HardDrive = /* @__PURE__ */ bold("HardDrive", HardDriveBold);
export const HardDrives = /* @__PURE__ */ bold("HardDrives", HardDrivesBold);
export const HandPointing = /* @__PURE__ */ bold("HandPointing", HandPointingBold);
export const Hash = /* @__PURE__ */ bold("Hash", HashBold);
export const Headphones = /* @__PURE__ */ bold("Headphones", HeadphonesBold);
export const Hourglass = /* @__PURE__ */ bold("Hourglass", HourglassBold);
export const House = /* @__PURE__ */ fillable("House", HouseBold, HouseFill);
export const Image = /* @__PURE__ */ bold("Image", ImageBold);
export const Info = /* @__PURE__ */ bold("Info", InfoBold);
export const Key = /* @__PURE__ */ bold("Key", KeyBold);
export const Keyboard = /* @__PURE__ */ bold("Keyboard", KeyboardBold);
export const Laptop = /* @__PURE__ */ bold("Laptop", LaptopBold);
export const Lightbulb = /* @__PURE__ */ fillable("Lightbulb", LightbulbBold, LightbulbFill);
export const Lightning = /* @__PURE__ */ fillable("Lightning", LightningBold, LightningFill);
export const List = /* @__PURE__ */ bold("List", ListBold);
export const ListChecks = /* @__PURE__ */ bold("ListChecks", ListChecksBold);
export const Lock = /* @__PURE__ */ bold("Lock", LockBold);
export const LinuxLogo = /* @__PURE__ */ bold("LinuxLogo", LinuxLogoBold);
export const LockKey = /* @__PURE__ */ bold("LockKey", LockKeyBold);
export const MagicWand = /* @__PURE__ */ bold("MagicWand", MagicWandBold);
export const MagnifyingGlass = /* @__PURE__ */ bold("MagnifyingGlass", MagnifyingGlassBold);
export const MagnifyingGlassMinus = /* @__PURE__ */ bold("MagnifyingGlassMinus", MagnifyingGlassMinusBold);
export const MagnifyingGlassPlus = /* @__PURE__ */ bold("MagnifyingGlassPlus", MagnifyingGlassPlusBold);
export const Megaphone = /* @__PURE__ */ bold("Megaphone", MegaphoneBold);
export const Microphone = /* @__PURE__ */ bold("Microphone", MicrophoneBold);
export const Minus = /* @__PURE__ */ still("Minus", MinusBold);
export const MinusCircle = /* @__PURE__ */ bold("MinusCircle", MinusCircleBold);
export const Moon = /* @__PURE__ */ bold("Moon", MoonBold);
export const Package = /* @__PURE__ */ bold("Package", PackageBold);
export const PaperPlaneTilt = /* @__PURE__ */ fillable("PaperPlaneTilt", PaperPlaneTiltBold, PaperPlaneTiltFill);
export const Paragraph = /* @__PURE__ */ bold("Paragraph", ParagraphBold);
export const Pause = /* @__PURE__ */ fillable("Pause", PauseBold, PauseFill);
export const PencilSimple = /* @__PURE__ */ bold("PencilSimple", PencilSimpleBold);
export const PencilSimpleLine = /* @__PURE__ */ bold("PencilSimpleLine", PencilSimpleLineBold);
export const Play = /* @__PURE__ */ fillable("Play", PlayBold, PlayFill);
export const PlayPause = /* @__PURE__ */ bold("PlayPause", PlayPauseBold);
export const Plug = /* @__PURE__ */ bold("Plug", PlugBold);
export const Plus = /* @__PURE__ */ bold("Plus", PlusBold);
export const PlusMinus = /* @__PURE__ */ bold("PlusMinus", PlusMinusBold);
export const Pulse = /* @__PURE__ */ bold("Pulse", PulseBold);
export const PushPin = /* @__PURE__ */ bold("PushPin", PushPinBold);
export const PushPinSlash = /* @__PURE__ */ bold("PushPinSlash", PushPinSlashBold);
export const Repeat = /* @__PURE__ */ bold("Repeat", RepeatBold);
export const Robot = /* @__PURE__ */ bold("Robot", RobotBold);
export const RocketLaunch = /* @__PURE__ */ bold("RocketLaunch", RocketLaunchBold);
export const Rows = /* @__PURE__ */ bold("Rows", RowsBold);
export const RowsPlusBottom = /* @__PURE__ */ bold("RowsPlusBottom", RowsPlusBottomBold);
export const RowsPlusTop = /* @__PURE__ */ bold("RowsPlusTop", RowsPlusTopBold);
export const Scroll = /* @__PURE__ */ bold("Scroll", ScrollBold);
export const SealCheck = /* @__PURE__ */ bold("SealCheck", SealCheckBold);
export const Shapes = /* @__PURE__ */ bold("Shapes", ShapesBold);
export const ShareNetwork = /* @__PURE__ */ bold("ShareNetwork", ShareNetworkBold);
export const Shield = /* @__PURE__ */ bold("Shield", ShieldBold);
export const ShieldCheck = /* @__PURE__ */ fillable("ShieldCheck", ShieldCheckBold, ShieldCheckFill);
export const ShieldSlash = /* @__PURE__ */ bold("ShieldSlash", ShieldSlashBold);
export const Shuffle = /* @__PURE__ */ bold("Shuffle", ShuffleBold);
export const SidebarSimple = /* @__PURE__ */ bold("SidebarSimple", SidebarSimpleBold);
export const SignIn = /* @__PURE__ */ bold("SignIn", SignInBold);
export const SignOut = /* @__PURE__ */ bold("SignOut", SignOutBold);
export const SkipBack = /* @__PURE__ */ bold("SkipBack", SkipBackBold);
export const SlackLogo = /* @__PURE__ */ fillable("SlackLogo", SlackLogoBold, SlackLogoFill);
export const SlidersHorizontal = /* @__PURE__ */ bold("SlidersHorizontal", SlidersHorizontalBold);
export const SortAscending = /* @__PURE__ */ bold("SortAscending", SortAscendingBold);
export const SortDescending = /* @__PURE__ */ bold("SortDescending", SortDescendingBold);
export const Sparkle = /* @__PURE__ */ bold("Sparkle", SparkleBold);
export const SpeakerHigh = /* @__PURE__ */ bold("SpeakerHigh", SpeakerHighBold);
export const SpeakerSlash = /* @__PURE__ */ bold("SpeakerSlash", SpeakerSlashBold);
export const Square = /* @__PURE__ */ fillable("Square", SquareBold, SquareFill);
export const SquaresFour = /* @__PURE__ */ bold("SquaresFour", SquaresFourBold);
export const Stack = /* @__PURE__ */ bold("Stack", StackBold);
export const Star = /* @__PURE__ */ bold("Star", StarBold);
export const Storefront = /* @__PURE__ */ bold("Storefront", StorefrontBold);
export const Sun = /* @__PURE__ */ bold("Sun", SunBold);
export const Table = /* @__PURE__ */ bold("Table", TableBold);
export const Tag = /* @__PURE__ */ bold("Tag", TagBold);
export const Target = /* @__PURE__ */ bold("Target", TargetBold);
export const Terminal = /* @__PURE__ */ bold("Terminal", TerminalBold);
export const TerminalWindow = /* @__PURE__ */ bold("TerminalWindow", TerminalWindowBold);
export const TextAlignLeft = /* @__PURE__ */ bold("TextAlignLeft", TextAlignLeftBold);
export const TextAa = /* @__PURE__ */ bold("TextAa", TextAaBold);
export const TextT = /* @__PURE__ */ bold("TextT", TextTBold);
export const Thermometer = /* @__PURE__ */ bold("Thermometer", ThermometerBold);
export const Timer = /* @__PURE__ */ bold("Timer", TimerBold);
export const Translate = /* @__PURE__ */ bold("Translate", TranslateBold);
export const Trash = /* @__PURE__ */ bold("Trash", TrashBold);
export const Tray = /* @__PURE__ */ fillable("Tray", TrayBold, TrayFill);
export const TreeStructure = /* @__PURE__ */ bold("TreeStructure", TreeStructureBold);
export const TreeView = /* @__PURE__ */ bold("TreeView", TreeViewBold);
export const TrendUp = /* @__PURE__ */ bold("TrendUp", TrendUpBold);
export const Trophy = /* @__PURE__ */ bold("Trophy", TrophyBold);
export const UploadSimple = /* @__PURE__ */ bold("UploadSimple", UploadSimpleBold);
export const User = /* @__PURE__ */ bold("User", UserBold);
export const UserMinus = /* @__PURE__ */ bold("UserMinus", UserMinusBold);
export const UserCircle = /* @__PURE__ */ fillable("UserCircle", UserCircleBold, UserCircleFill);
export const UserPlus = /* @__PURE__ */ bold("UserPlus", UserPlusBold);
export const Users = /* @__PURE__ */ bold("Users", UsersBold);
export const Wallet = /* @__PURE__ */ bold("Wallet", WalletBold);
export const Warning = /* @__PURE__ */ bold("Warning", WarningBold);
export const WarningCircle = /* @__PURE__ */ bold("WarningCircle", WarningCircleBold);
export const WarningOctagon = /* @__PURE__ */ bold("WarningOctagon", WarningOctagonBold);
export const WindowsLogo = /* @__PURE__ */ bold("WindowsLogo", WindowsLogoBold);
export const Wrench = /* @__PURE__ */ bold("Wrench", WrenchBold);
export const X = /* @__PURE__ */ still("X", XBold);
export const XCircle = /* @__PURE__ */ still("XCircle", XCircleBold, XCircleFill);
export const XSquare = /* @__PURE__ */ still("XSquare", XSquareBold);

// Phosphor has one robot only, so the agent and its subagents share this own drawing: a humanoid
// bust with a visor. It is drawn at Phosphor's bold stroke, and every weight draws the same shape.
const agentRobotShape = createElement(
  "g",
  { fill: "none", stroke: "currentColor", strokeWidth: 22, strokeLinecap: "round", strokeLinejoin: "round" },
  createElement("circle", { cx: 128, cy: 88, r: 54 }),
  createElement("line", { x1: 100, y1: 88, x2: 156, y2: 88, strokeWidth: 26 }),
  createElement("path", { d: "M40 232a88 72 0 0 1 176 0" }),
);
const agentRobotWeights = new Map<IconWeight, ReturnType<typeof createElement>>(
  (["thin", "light", "regular", "bold", "fill", "duotone"] as const).map((w) => [w, agentRobotShape]),
);
/** The agent and subagents icon. */
export const AgentRobot: Icon = forwardRef<SVGSVGElement, IconProps>((props, ref) =>
  createElement(SSRBase, { ref, ...props, weights: agentRobotWeights }),
);
AgentRobot.displayName = "AgentRobot";
